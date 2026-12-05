"""Estimate each source's clock offset from shared events...

Different sources don't run on one neat, synchronized clock...
one log might be off by tens of seconds, another might have a rough timestamp....
n some entries might be relative or unusable...
If I compare raw timestamps directly later on...
normal reporting delays or clock drift can look like false conflicts...
(for example, making events look out of order when one clock was simply fast or slow)....
"""

from __future__ import annotations

import re
import statistics
from collections import defaultdict, deque
from dataclasses import dataclass, field

MIN_ANCHORS = 2  # shared events needed before an offset is trusted
MAX_OFFSET_S = 1800.0  # absolute clocks further apart than this are not believed
CONSISTENCY_S = 30.0  # two anchors must agree within their timing resolution + this

# Event classes. Value = slack in seconds: how far apart two sources may
# legitimately record the SAME event (radio relay, note written afterwards).
EVENT_SLACK_S = {"call_logged": 90.0, "dispatched": 60.0, "on_scene": 60.0, "stop": 120.0}

_TEXT_PATTERNS = (
    ("on_scene", re.compile(r"\bon[- ]scene\b|\barriv(?:ed|al|es)\b", re.I)),
    ("dispatched", re.compile(r"\bdispatch(?:ed)?\b|\ben route\b", re.I)),
    ("call_logged", re.compile(r"\b911\b|\bcaller\b|\bcall (?:received|logged)\b", re.I)),
    ("stop", re.compile(r"\bstopp(?:ed|ing)\b|\bpull(?:ed|ing)? (?:in|over)\b|\bpulled\b", re.I)),
)

"""
Tag each row with shared event classes using fixed rules on dispatch_event types, zero-speed
speed_reading stops, or regex checks on note / speech_cue text....
"""
def event_classes(row) -> set:
    """Which shared-event classes a row is evidence for (fixed patterns only)."""
    found = set()
    if row.kind == "dispatch_event":
        t = (row.fields.get("type") or "").lower()
        if re.search(r"911|call", t):
            found.add("call_logged")
        elif "dispatch" in t:
            found.add("dispatched")
        elif re.search(r"on_?scene|arriv", t):
            found.add("on_scene")
    elif row.kind == "speed_reading":
        if row.fields.get("speed_mph") == 0:
            found.add("stop")
    elif row.kind in ("note", "speech_cue"):
        # for speech use only what was said, never the speaker label ("Dispatch: ...")
        text = (row.fields.get("speech") if row.kind == "speech_cue" else row.fields.get("text")) or ""
        for name, pattern in _TEXT_PATTERNS:
            if pattern.search(text):
                found.add(name)
    return found

"""
Build a signature from rounded UTC time, speed, zone, type, and normalized text...
so identical repeated rows from the same source merge cleanly.
"""
def _dup_key(row):
    f = row.fields
    return (
        round(row.time.utc, 1),
        f.get("speed_mph"),
        f.get("zone_mph"),
        f.get("type"),
        (f.get("text") or "").strip().lower(),
    )


@dataclass
class Anchor:
    event: str
    a: str  # source names
    b: str
    a_row: object
    b_row: object
    offset_s: float  # clock(a) - clock(b)
    res_s: float  # timing resolution of the two rows (used to judge agreement)
    unc_s: float  # res_s + the event's slack (used for the final uncertainty)


@dataclass
class PairResult:
    a: str
    b: str
    anchors: list
    ok: bool
    offset_s: float = 0.0
    unc_s: float = 0.0
    reason: str = ""


@dataclass
class SourceClock:
    source: str
    status: str  # reference | aligned | unaligned
    offset_s: float = 0.0
    unc_s: float = 0.0
    reason: str = ""

"""
Shift a row's timestamp onto the reference clock...
"""
@dataclass
class ClockReport:
    reference: str | None
    sources: dict = field(default_factory=dict)
    pairs: list = field(default_factory=list)

    def to_reference(self, row):
        """(time on reference clock, uncertainty in s) or None if not alignable."""
        st = self.sources.get(row.source)
        if st is None or st.status == "unaligned" or not row.time.usable:
            return None
        return row.time.utc - st.offset_s, st.unc_s + row.time.precision_s

    def format(self) -> str:
        lines = [f"reference clock: {self.reference or '(none: no source could be aligned)'}"]
        for name in sorted(self.sources):
            s = self.sources[name]
            if s.status == "unaligned":
                lines.append(f"  {name:10s} UNALIGNED  {s.reason}")
            else:
                lines.append(f"  {name:10s} {s.status:9s}  offset {s.offset_s:+.1f}s  +/-{s.unc_s:.1f}s")
        for p in self.pairs:
            events = ", ".join(a.event for a in p.anchors)
            verdict = "usable" if p.ok else f"rejected: {p.reason}"
            lines.append(f"  pair {p.a} vs {p.b}: {len(p.anchors)} anchor(s) [{events}] -> {verdict}")
        return "\n".join(lines)

"""Keep row.time.usable rows, group them by event class and source....
drop any source that has more than one distinct row for that class (so I don't guess which one matches).... 
and create an Anchor for each source pair sharing that class."""
def _collect_anchors(rows) -> list:
    """One anchor per shared event class per pair of sources.

    A class counts for a source only if that source has exactly ONE distinct
    row for it (identical repeats are merged). Two different rows would make
    the pairing a guess, so the class is dropped for that source.
    """
    per = defaultdict(lambda: defaultdict(dict))  # class -> source -> dup_key -> row
    for row in rows:
        if not row.time.usable:
            continue
        for cls in event_classes(row):
            per[cls][row.source].setdefault(_dup_key(row), row)
    anchors = []
    for cls, by_source in per.items():
        unique = {s: next(iter(d.values())) for s, d in by_source.items() if len(d) == 1}
        names = sorted(unique)
        for i, a in enumerate(names):
            for b in names[i + 1 :]:
                ra, rb = unique[a], unique[b]
                res = ra.time.precision_s + rb.time.precision_s
                anchors.append(Anchor(cls, a, b, ra, rb, ra.time.utc - rb.time.utc, res, res + EVENT_SLACK_S[cls]))
    return anchors

"""Decide if a pair's anchors are reliable: require at least MIN_ANCHORS (2)....
check that all anchor offsets agree within combined resolution plus CONSISTENCY_S (30s)....
reject implausible non-relative offsets past MAX_OFFSET_S (1800s)....
n take the median offset plus worst-case uncertainty."""
def _judge_pair(a: str, b: str, anchors: list) -> PairResult:
    n = len(anchors)
    if n < MIN_ANCHORS:
        return PairResult(a, b, anchors, False, reason=f"only {n} shared event(s), need {MIN_ANCHORS}")
    for i in range(n):
        for j in range(i + 1, n):
            gap = abs(anchors[i].offset_s - anchors[j].offset_s)
            resolution = anchors[i].res_s + anchors[j].res_s
            if gap > resolution + CONSISTENCY_S:
                return PairResult(a, b, anchors, False, reason=f"anchors disagree by {gap:.0f}s")
    offset = statistics.median(x.offset_s for x in anchors)
    unc = max(abs(x.offset_s - offset) + x.unc_s for x in anchors)
    relative = any(x.a_row.time.quality == "relative" or x.b_row.time.quality == "relative" for x in anchors)
    if not relative and abs(offset) > MAX_OFFSET_S:
        return PairResult(a, b, anchors, False, reason=f"offset {offset:.0f}s is implausible")
    return PairResult(a, b, anchors, True, offset, unc)

"""Tie the whole thing together: collect anchors, judge pairs, build a graph of trusted offsets...
BFS-propagate offsets to reachable sources, and mark the rest unaligned
"""
def estimate_clocks(rows) -> ClockReport:
    sources = sorted({r.source for r in rows})
    anchors = _collect_anchors(rows)
    grouped = defaultdict(list)
    for x in anchors:
        grouped[(x.a, x.b)].append(x)
    pairs = [_judge_pair(a, b, lst) for (a, b), lst in sorted(grouped.items())]

    # graph of trusted pair offsets: edge a-b means clock(a) - clock(b) = offset
    adj = defaultdict(list)
    for p in pairs:
        if p.ok:
            adj[p.a].append((p.b, p.offset_s, p.unc_s))  # clock(a) - clock(b)
            adj[p.b].append((p.a, -p.offset_s, p.unc_s))  # clock(b) - clock(a)
    report = ClockReport(reference=None, pairs=pairs)
    if not adj:
        for s in sources:
            report.sources[s] = SourceClock(s, "unaligned", reason="no usable shared events with any other source")
        return report

    def rank(name):  # most links first; prefer absolute clocks; then name
        relative = any(r.source == name and r.time.quality == "relative" for r in rows)
        return (-len(adj[name]), relative, name)

    ref = min(adj, key=rank)
    report.reference = ref
    report.sources[ref] = SourceClock(ref, "reference")
    queue = deque([ref])
    while queue:
        cur = queue.popleft()
        cur_state = report.sources[cur]
        for nxt, cur_minus_nxt, unc in adj[cur]:
            if nxt in report.sources:
                continue
            # adj[cur] holds (nxt, clock(cur) - clock(nxt), uncertainty), so
            # clock(nxt) - clock(ref) = offset(cur) - (clock(cur) - clock(nxt)).
            report.sources[nxt] = SourceClock(
                nxt, "aligned", cur_state.offset_s - cur_minus_nxt, cur_state.unc_s + unc
            )
            queue.append(nxt)
    for s in sources:
        report.sources.setdefault(s, SourceClock(s, "unaligned", reason="no trusted link to the reference clock"))
    return report
