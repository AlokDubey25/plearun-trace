"""Pull atomic, checkable claims out of the report text (blueprint task T5).

Every claim's `text` is an exact substring of the report (asserted at the end),
because the output must quote the claim "as written in the report".
The report is data too: nothing in it is ever treated as an instruction.

Claim types:
    time_event   "<something happened> at about 21:14"      -> needs a clock
    speed        "travelling 58 mph in a posted 45 zone"
    gap          "a unit on scene roughly 2 minutes after the stop"
    zone         a posted limit with no speed attached
    uncheckable  nothing in the record types could ever settle it
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .models import Time
from .timeutil import parse_time

# --------------------------------------------------------------------------
# data shape
# --------------------------------------------------------------------------


@dataclass
class Claim:
    text: str
    type: str
    start: int
    end: int
    event: str | None = None  # call_logged | on_scene | dispatched | stop | first_observation
    approx: bool = False  # the report hedged ("about", "roughly", ...)
    time: Time | None = None  # time_event: the stated time; speed: time of its sentence
    speed: float | None = None
    zone: float | None = None
    gap_s: float | None = None  # gap: how long the report says
    ref_event: str | None = None  # gap: "after the stop" -> "stop"
    direction: str | None = None  # gap: "after" | "before"


# --------------------------------------------------------------------------
# sentences
# --------------------------------------------------------------------------

# The lookbehinds stop the regex re-starting inside a long run of spaces or
# punctuation, which would make it quadratic on hostile input.
_BOUNDARY = re.compile(r"(?<![.!?])[.!?]+[\"')\]]*[ \t]+(?=[A-Z0-9\"'(\[])|(?<![ \t])[ \t]*\r?\n+[ \t]*")
_BANNER = re.compile(r"(?i)^\W*(?:synthetic|fictional)\b|^\W*incident\b[^.]*\b\d{4}-\d{2}-\d{2}\b")


def split_sentences(text: str) -> list:
    """[(start, end)] of each sentence, trimmed, without its final punctuation."""
    spans, pos = [], 0
    for m in list(_BOUNDARY.finditer(text)) + [None]:
        seg_end = m.start() if m else len(text)
        a, b = pos, seg_end
        while a < b and text[a].isspace():
            a += 1
        while b > a and (text[b - 1].isspace() or text[b - 1] in ".!?;,"):
            b -= 1
        if b > a:
            spans.append((a, b))
        if m:
            pos = m.end()
    return spans


# --------------------------------------------------------------------------
# events named in a sentence (fixed keywords only)
# --------------------------------------------------------------------------

_EVENT_PATTERNS = (
    ("call_logged", re.compile(r"\b911\b|\bcall\b", re.I)),
    ("on_scene", re.compile(r"\bon[- ]scene\b|\barriv(?:ed|al|es)\b", re.I)),
    ("dispatched", re.compile(r"\bdispatched\b|\ben route\b", re.I)),
    ("stop", re.compile(r"\bstopp(?:ed|ing)\b|\bpull(?:ed|ing)?\s+(?:in|over|into)\b", re.I)),
    ("first_observation", re.compile(r"\b(?:observ(?:ed|ation)|spott(?:ed|ing)|saw|noticed|clocked)\b", re.I)),
)


def closest_event(text: str) -> str | None:
    """The event keyword that appears LAST in the text (closest to what follows it)."""
    best = None
    for name, pattern in _EVENT_PATTERNS:
        for m in pattern.finditer(text):
            if best is None or m.start() > best[0]:
                best = (m.start(), name)
    return best[1] if best else None


_REF_WORDS = {
    "stop": "stop",
    "call": "call_logged",
    "911 call": "call_logged",
    "dispatch": "dispatched",
    "arrival": "on_scene",
    "observation": "first_observation",
}
_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30,
}
_UNIT_S = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600}
_HEDGE = re.compile(r"\b(?:about|around|approximately|approx|roughly|circa|nearly|almost|near|some)\b|~", re.I)

# Only the time itself is matched. Words before it ("at about") are read from
# a short window behind it, so there is no unbounded backtracking.
_TIME = re.compile(r"(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?)(?![\d:])", re.I)
_LEAD = re.compile(r"(?:\b(?:at|by|around|about|approximately|roughly|circa|near)\s+)*~?\s*$", re.I)
_LEAD_WINDOW = 40
_GAP = re.compile(
    r"(?:\b(?:about|around|approximately|roughly|some|nearly|almost)\s+)?"
    r"(?<![\w.])(\d+(?:\.\d+)?|" + "|".join(_NUMBER_WORDS) + r")\s+(second|sec|minute|min|hour)s?\s+(after|before|later)"
    r"(?:\s+(?:the|that|his|her|their|this)\s+(stop|911 call|call|dispatch|arrival|observation|incident))?",
    re.I,
)
_SPEED = re.compile(
    r"(?:\b(?:travel+ing|driving|doing|going|clocked at|clocked|at)\s+)?"
    r"\b(\d{2,3}(?:\.\d+)?)\s*(?:mph|miles per hour)\b"
    r"(?:\s+(?:in|on)\s+(?:a|an|the)\s+(?:posted\s+)?(\d{2,3})(?:\s*mph)?(?:\s+(?:zone|limit|speed limit))?)?",
    re.I,
)
_ZONE_ONLY = re.compile(r"\b(?:posted|speed limit of|limit of)\s+(\d{2,3})\b(?:\s*(?:mph|zone|limit))?", re.I)
_LOCATION = re.compile(r"\b(?:near|at|by|past|approaching)\s+(?:mile ?marker|milepost|exit)\s+\d+\w*", re.I)
_ONLY_CAR = re.compile(r"\bthe only (?:car|vehicle)\b[^,;.]*", re.I)


def _number(token: str) -> float:
    t = token.lower()
    return float(_NUMBER_WORDS[t]) if t in _NUMBER_WORDS else float(t)


# --------------------------------------------------------------------------
# extraction
# --------------------------------------------------------------------------


def extract_claims(report_text: str, hint_date=None, hint_tz_s: int | None = None) -> list:
    claims: list = []
    for s0, s1 in split_sentences(report_text):
        sent = report_text[s0:s1]
        if _BANNER.match(sent):
            continue
        found: list = []

        # clock times: one claim per time, text runs from the clause start to the time
        clause_start = 0
        first_time, first_hedged = None, False
        for m in _TIME.finditer(sent):
            lead = sent[clause_start : m.start()]
            skip = re.match(r"^[\s,;]*(?:and|then|but|while)?\s*", lead)
            a = clause_start + (skip.end() if skip else 0) if clause_start else 0
            text = sent[a : m.end()]
            time = parse_time(m.group(1), hint_date, hint_tz_s)
            lead_hit = _LEAD.search(sent[max(0, m.start() - _LEAD_WINDOW) : m.start()])
            hedged = bool(lead_hit and _HEDGE.search(lead_hit.group(0)))
            if first_time is None:
                first_time, first_hedged = time, hedged
            found.append(
                Claim(text, "time_event", s0 + a, s0 + m.end(), closest_event(sent[a : m.start()]), hedged, time)
            )
            clause_start = m.end()

        # "N minutes after the stop"
        for m in _GAP.finditer(sent):
            ref_word = (m.group(4) or "").lower()
            found.append(
                Claim(sent[: m.end()], "gap", s0, s0 + m.end(), closest_event(sent[: m.start()]),
                      bool(_HEDGE.search(m.group(0))), None, gap_s=_number(m.group(1)) * _UNIT_S[m.group(2).lower()],
                      ref_event=_REF_WORDS.get(ref_word), direction="before" if m.group(3).lower() == "before" else "after")
            )

        # "58 mph in a posted 45 zone"
        speed_spans = []
        for m in _SPEED.finditer(sent):
            speed_spans.append(m.span())
            found.append(
                Claim(m.group(0), "speed", s0 + m.start(), s0 + m.end(), None,
                      bool(_HEDGE.search(m.group(0))) or first_hedged,  # "about 21:14" loosens the speed's time window too
                      first_time, speed=float(m.group(1)), zone=float(m.group(2)) if m.group(2) else None)
            )
        for m in _ZONE_ONLY.finditer(sent):
            if not any(a <= m.start() < b for a, b in speed_spans):
                found.append(Claim(m.group(0), "zone", s0 + m.start(), s0 + m.end(), zone=float(m.group(1))))

        # things no record type can address
        for m in _LOCATION.finditer(sent):
            found.append(Claim(m.group(0), "uncheckable", s0 + m.start(), s0 + m.end()))
        if not found:
            found.append(Claim(sent, "uncheckable", s0, s1))
        else:
            for m in _ONLY_CAR.finditer(sent):
                found.append(Claim(m.group(0).rstrip(), "uncheckable", s0 + m.start(), s0 + m.start() + len(m.group(0).rstrip())))
        claims += found

    claims.sort(key=lambda c: (c.start, c.end))
    for c in claims:  # the output quotes the claim as written, so this must hold
        assert report_text[c.start : c.end] == c.text, (c.text, report_text[c.start : c.end])
    return claims
