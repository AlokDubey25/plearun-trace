"""Decision engine: one finding per claim (blueprint tasks T6; rules in section 6).

The three ideas that protect against a false `conflict`:

1. A time comparison uses a record's clock only if clocks.py aligned that
   source. Otherwise the claim is `not_settled`.
2. A `conflict` on a time also needs the report's own clock frame validated:
   at least FRAME_CLAIMS_NEEDED other time claims must already agree with
   aligned records. If every record is shifted, every claim looks wrong.
3. Spoken or written STATEMENTS ("58 in a 45", "stopped at lot ~21:16") are
   not clock readings, so they may support a `match` without alignment.
   They can never produce a `conflict`.

Any doubt (several rows fit, rows disagree with each other, an in-between gap)
gives `not_settled`. This module never builds a finding dict; it returns
Decisions and emit.py turns them into findings after checking the quote.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field

from .claims import Claim
from .clocks import dup_key, event_classes
from .loaders import _TIME_KEYS
from .timeutil import parse_time

TOL_EXACT_S = 60.0  # a time stated to the minute may be this far from a record
TOL_APPROX_S = 180.0  # ...and this far when the report says "about"
CONFLICT_FACTOR = 2.0  # a conflict needs a gap this many times the allowed gap
GAP_TOL_EXACT_S = 30.0
GAP_TOL_APPROX_S = 60.0
GAP_ROUNDING_S = 30.0  # "2 minutes" is rounded to the minute
FRAME_CLAIMS_NEEDED = 2
MAX_PAIRS = 50_000

_OBSERVE = re.compile(r"\b(?:observ(?:ed|ation)|spott(?:ed|ing)|saw|noticed)\b", re.I)
_NEGATION = re.compile(r"\b(?:not|never|no|without|cannot)\b|n't", re.I)
_CLOCK_IN_TEXT = re.compile(r"(?<![\d:.])(\d{1,2}:\d{2}(?::\d{2})?)(?![\d:])")


@dataclass
class Decision:
    claim: Claim
    finding: str
    row: object = None
    quote: str | None = None
    reason: str = ""


# --------------------------------------------------------------------------
# evidence index
# --------------------------------------------------------------------------


def evidence_classes(row) -> set:
    found = set(event_classes(row))
    if row.kind in ("note", "speech_cue") and _OBSERVE.search(row_text(row)):
        found.add("first_observation")
    return found


def row_text(row) -> str:
    if row.kind == "speech_cue":
        return row.fields.get("speech") or ""
    if row.kind == "note":
        return row.fields.get("text") or ""
    return ""


def is_weak(row) -> bool:
    """A camera reading of speed 0 is weak evidence of a 'stop': never enough for a conflict."""
    return row.kind == "speed_reading"


class Evidence:
    def __init__(self, rows, clocks, hint_date=None, hint_tz_s=None):
        self.clocks, self.hint_date, self.hint_tz_s = clocks, hint_date, hint_tz_s
        self.by_class = defaultdict(list)
        self.text_rows = []
        self.aligned = {}  # id(row) -> (time on reference clock, uncertainty)
        cameras = []
        for row in rows:
            try:
                classes = evidence_classes(row)
            except Exception:  # a malformed row is skipped, never fatal
                continue
            for cls in classes:
                self.by_class[cls].append(row)
            if row.kind in ("note", "speech_cue"):
                self.text_rows.append(row)
            a = clocks.to_reference(row)
            if a is not None:
                self.aligned[id(row)] = a
                if row.kind == "speed_reading":
                    cameras.append((a[0], a[1], row))
        cameras.sort(key=lambda x: x[0])
        self.cameras = cameras
        self.cam_times = [x[0] for x in cameras]
        self.cam_max_unc = max((x[1] for x in cameras), default=0.0)

    @staticmethod
    def distinct(rows) -> list:
        seen, out = set(), []
        for row in rows:
            if not row.time.usable and row.kind not in ("note", "speech_cue"):
                continue
            key = (row.source, dup_key(row) if row.time.usable else row.raw)
            if key not in seen:
                seen.add(key)
                out.append(row)
        return out


def quote_for(row, how: str = "text"):
    """A fragment copied from the row's raw text, or None. emit.py re-checks it."""
    cands = []
    if row.kind == "speed_reading":
        cands.append(row.raw.strip())
    elif row.kind == "note":
        cands += [row.raw.strip()] if how == "timestamp" else [row.fields.get("text"), row.raw.strip()]
    elif row.kind == "speech_cue":
        cands += [row.fields.get("speech"), row.fields.get("text")]
    elif row.kind == "dispatch_event":
        for key in _TIME_KEYS:
            m = re.search(r'"%s"\s*:\s*(?:"(?:[^"\\]|\\.)*"|[0-9.eE+-]+)' % key, row.raw)
            if m:
                cands.append(m.group(0))
                break
    cands.append(row.raw.strip())
    for q in cands:
        if isinstance(q, str) and q.strip() and q in row.raw:
            return q
    return None


# --------------------------------------------------------------------------
# time claims
# --------------------------------------------------------------------------


@dataclass
class TimeEval:
    claim: Claim
    problem: str = ""
    agree: list = field(default_factory=list)  # (|gap|, row)  strong aligned records that agree
    agree_weak: list = field(default_factory=list)  # same, but only a weak camera reading
    far: list = field(default_factory=list)  # (|gap|, row)  strong aligned records far away
    in_between: bool = False
    face_value: bool = False  # an UNALIGNED record agrees if taken at face value
    text_support: list = field(default_factory=list)  # (|gap|, row, quote)
    known_rows: int = 0


def evaluate_time(claim: Claim, ev: Evidence) -> TimeEval:
    e = TimeEval(claim)
    if claim.event is None:
        e.problem = "the report does not say which event this time belongs to"
        return e
    if claim.time is None or claim.time.utc is None:
        e.problem = "the time could not be placed on a date"
        return e
    t = claim.time.utc
    base = TOL_APPROX_S if claim.approx else TOL_EXACT_S
    rows = ev.distinct(ev.by_class.get(claim.event, []))
    e.known_rows = len(rows)
    for row in rows:
        if row.kind in ("note", "speech_cue") and not _NEGATION.search(row_text(row)):
            for m in _CLOCK_IN_TEXT.finditer(row_text(row)):
                ts = parse_time(m.group(1), ev.hint_date, ev.hint_tz_s)
                if ts.utc is not None and abs(t - ts.utc) <= base + ts.precision_s:
                    e.text_support.append((abs(t - ts.utc), row, row_text(row)))
        if not row.time.usable:
            continue
        a = ev.aligned.get(id(row))
        if a is not None:
            gap, allowed = t - a[0], base + a[1]
            if abs(gap) <= allowed:
                (e.agree_weak if is_weak(row) else e.agree).append((abs(gap), row))
            elif abs(gap) > CONFLICT_FACTOR * allowed:
                if not is_weak(row):
                    e.far.append((abs(gap), row))
            else:
                e.in_between = True
        elif row.time.quality != "relative" and abs(t - row.time.utc) <= base + row.time.precision_s:
            e.face_value = True
    return e


def decide_time(e: TimeEval, frame_ok: bool) -> Decision:
    c = e.claim
    if e.problem:
        return Decision(c, "not_settled", reason=e.problem)
    if e.agree:
        if e.far or e.in_between:  # a more precise record disagrees: do not hide behind the vaguer one
            return Decision(c, "not_settled", reason="aligned records disagree with each other about this event")
        gap, row = min(e.agree, key=lambda x: x[0])
        return Decision(c, "match", row, quote_for(row, "timestamp"),
                        f"{row.source} row {row.row} is {gap:.0f}s from the claim on the aligned clock")
    if e.text_support:
        if e.far or e.in_between:
            return Decision(c, "not_settled", reason="a statement agrees but an aligned record disagrees")
        gap, row, _ = min(e.text_support, key=lambda x: x[0])
        return Decision(c, "match", row, quote_for(row, "text"),
                        f"{row.source} row {row.row} states a time {gap:.0f}s from the claim (a statement, not a clock reading)")
    if e.far and frame_ok and not e.in_between and not e.face_value:
        gap, row = min(e.far, key=lambda x: x[0])
        return Decision(c, "conflict", row, quote_for(row, "timestamp"),
                        f"{row.source} row {row.row} is {gap:.0f}s away on the aligned clock and the report's clock frame is validated")
    if e.agree_weak and not e.far:
        why = "only a camera reading of speed 0 lines up, and that cannot identify this vehicle"
    elif e.far and not frame_ok:
        why = "a record disagrees, but too few other claims agree with aligned records to trust the report's clock frame"
    elif e.far:
        why = "records disagree in a way that could still be explained by timing"
    elif e.known_rows == 0:
        why = "no record of this event"
    else:
        why = "records of this event exist but their clocks could not be aligned"
    return Decision(c, "not_settled", reason=why)


# --------------------------------------------------------------------------
# speed claims
# --------------------------------------------------------------------------


def _fmt(x: float) -> str:
    return str(int(x)) if float(x) == int(x) else repr(float(x))


def decide_speed(c: Claim, ev: Evidence, frame_ok: bool) -> Decision:
    S, Z = re.escape(_fmt(c.speed)), (re.escape(_fmt(c.zone)) if c.zone is not None else None)
    pat_s = re.compile(r"(?<![\d.:])%s(?![\d.:])\s*(?:mph|miles per hour|in\s+(?:a|an|the)\s+(?:posted\s+)?\d{2,3})" % S, re.I)
    pat_z = re.compile(r"in\s+(?:a|an|the)\s+(?:posted\s+)?%s\b|\b%s\s*(?:mph\s+)?(?:zone|limit)\b" % (Z, Z), re.I) if Z else None
    text_hit = None
    for row in ev.text_rows:
        if _NEGATION.search(row_text(row)):
            continue
        m = pat_s.search(row.raw)
        if not m:
            continue
        end = m.end()
        if pat_z:
            z = pat_z.search(row.raw, m.start())
            if not z:
                continue
            end = max(end, z.end())
        text_hit = (row, row.raw[m.start() : end])
        break

    cam_support, cam_conflict, cam_n = None, None, 0
    if c.time is not None and c.time.utc is not None and ev.cameras:
        base = TOL_APPROX_S if c.approx else TOL_EXACT_S
        t, w = c.time.utc, base + ev.cam_max_unc
        lo, hi = bisect_left(ev.cam_times, t - w), bisect_right(ev.cam_times, t + w)
        scored = []
        for tref, unc, row in ev.cameras[lo:hi]:
            speed = row.fields.get("speed_mph")
            if speed and abs(t - tref) <= base + unc:  # speed 0 is a stopped car, not a travelling one
                scored.append((abs(t - tref), row))
        scored.sort(key=lambda x: x[0])
        cands = Evidence.distinct([r for _, r in scored])  # nearest first, identical repeats merged
        gaps = {id(r): g for g, r in scored}
        cam_n = len(cands)

        def fits(r):
            return r.fields["speed_mph"] == c.speed and (c.zone is None or r.fields.get("zone_mph") in (None, c.zone))

        if cands:
            nearest = cands[0]
            clear = len(cands) == 1 or gaps[id(nearest)] <= 0.5 * gaps[id(cands[1])]
            if all(fits(r) for r in cands) or (clear and fits(nearest)):
                cam_support = nearest if fits(nearest) else next(r for r in cands if fits(r))
            elif len(cands) == 1:
                cam_conflict = nearest

    if cam_support is not None and not cam_conflict:
        return Decision(c, "match", cam_support, quote_for(cam_support, "timestamp"),
                        f"camera {cam_support.source} row {cam_support.row} reads {S} in the aligned window")
    if text_hit is not None:
        if cam_conflict is not None:
            return Decision(c, "not_settled", reason="a statement agrees but the only aligned camera reading differs")
        row, quote = text_hit
        return Decision(c, "match", row, quote, f"{row.source} row {row.row} states the same speed (a statement)")
    if cam_conflict is not None and frame_ok:
        r = cam_conflict
        return Decision(c, "conflict", r, quote_for(r, "timestamp"),
                        f"the only aligned camera reading in the window is {r.fields['speed_mph']}/{r.fields.get('zone_mph')}")
    if cam_conflict is not None:
        return Decision(c, "not_settled", reason="a camera reading differs but the report's clock frame is not validated")
    if cam_n > 1:
        return Decision(c, "not_settled", reason="several camera readings fall in the window and none fits uniquely")
    if not ev.cameras:
        return Decision(c, "not_settled", reason="no statement matches and no camera clock could be aligned")
    return Decision(c, "not_settled", reason="no aligned camera reading in the window")


# --------------------------------------------------------------------------
# gap claims ("N minutes after the stop")
# --------------------------------------------------------------------------


def decide_gap(c: Claim, ev: Evidence) -> Decision:
    if c.event is None or c.ref_event is None or c.gap_s is None:
        return Decision(c, "not_settled", reason="cannot tell which two events the gap is between")
    E = [r for r in ev.distinct(ev.by_class.get(c.event, [])) if r.time.usable]
    R = [r for r in ev.distinct(ev.by_class.get(c.ref_event, [])) if r.time.usable]
    if not E or not R:
        return Decision(c, "not_settled", reason="no record of one of the two events")
    if len(E) * len(R) > MAX_PAIRS:
        return Decision(c, "not_settled", reason="too many candidate event pairs to identify the events")
    expected = c.gap_s if c.direction == "after" else -c.gap_s
    base = (GAP_TOL_APPROX_S if c.approx else GAP_TOL_EXACT_S) + GAP_ROUNDING_S
    pairs = []
    for e in E:
        for r in R:
            if e is r:
                continue
            if e.source == r.source:  # same clock: the offset cancels out
                diff, unc = e.time.utc - r.time.utc, e.time.precision_s + r.time.precision_s
            elif id(e) in ev.aligned and id(r) in ev.aligned:
                (te, ue), (tr, ur) = ev.aligned[id(e)], ev.aligned[id(r)]
                diff, unc = te - tr, ue + ur
            else:
                continue
            pairs.append((e, r, diff, base + unc))
    if not pairs:
        return Decision(c, "not_settled", reason="the two events are on clocks that could not be aligned with each other")
    def deviation(p):
        return abs(p[2] - expected)

    close = [p for p in pairs if deviation(p) <= p[3]]
    far = [p for p in pairs if deviation(p) > CONFLICT_FACTOR * p[3]]
    if len(close) == len(pairs):  # every way of pairing the events fits (e.g. two sources saw the same events)
        e, r, diff, _ = min(close, key=deviation)
        return Decision(c, "match", e, quote_for(e, "timestamp"),
                        f"{e.source} row {e.row} and {r.source} row {r.row} are {diff:.0f}s apart (claim {expected:.0f}s)")
    if len(far) == len(pairs) and not any(is_weak(p[0]) or is_weak(p[1]) for p in pairs):
        e, r, diff, _ = min(far, key=deviation)
        return Decision(c, "conflict", e, quote_for(e, "timestamp"),
                        f"every way of pairing the events gives about {diff:.0f}s; the claim says {expected:.0f}s")
    if close:
        return Decision(c, "not_settled", reason="some pairings of the events fit and some do not, so they cannot be identified")
    return Decision(c, "not_settled", reason="the gap is off by an amount that timing error could still explain")


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def decide_all(claims, rows, clocks, hint_date=None, hint_tz_s=None) -> list:
    ev = Evidence(rows, clocks, hint_date, hint_tz_s)
    evals = {}
    for c in claims:
        if c.type == "time_event":
            try:
                evals[id(c)] = evaluate_time(c, ev)
            except Exception:  # never let one claim stop the others
                evals[id(c)] = TimeEval(c, problem="internal error while reading the evidence")
    # only claims that every aligned record agrees on can vouch for the report's clock frame
    clean = sum(1 for e in evals.values() if e.agree and not e.far and not e.in_between)
    frame_ok = clean >= FRAME_CLAIMS_NEEDED
    out = []
    for c in claims:
        try:
            if c.type == "uncheckable":
                d = Decision(c, "not_checkable", reason="no record type in the pack can address this")
            elif c.type == "time_event":
                d = decide_time(evals[id(c)], frame_ok)
            elif c.type == "speed":
                d = decide_speed(c, ev, frame_ok)
            elif c.type == "gap":
                d = decide_gap(c, ev)
            else:
                d = Decision(c, "not_settled", reason="a posted limit alone cannot be tied to a place in the records")
        except Exception as exc:
            d = Decision(c, "not_settled", reason=f"internal error ({type(exc).__name__}); not settled to be safe")
        out.append(d)
    return out
