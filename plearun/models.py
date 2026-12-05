"""Plain data shapes shared by every module....

Nothing here does any work. Every other module only reads or builds these.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Time:
    """A moment on ONE source's clock, in seconds.

    utc      seconds since the epoch (or seconds from video start when quality
             is "relative"); None when the value could not be placed.
    quality  "absolute"  had a timezone or was an epoch value
             "naive"     a clock time with no timezone (we assumed one)
             "relative"  offset from the start of a recording (VTT)
             "unknown"   could not be parsed
    precision_s  smallest step we trust: 1 for seconds, 60 for HH:MM.
    flags    what we assumed, e.g. ("assumed_tz",).
    """

    utc: float | None = None
    quality: str = "unknown"
    precision_s: float = 1.0
    flags: tuple = ()

    @property
    def usable(self) -> bool:
        return self.utc is not None and self.quality != "unknown"


UNKNOWN_TIME = Time()


@dataclass
class Row:
    """One record line, from any file."""

    file: str  # record file name, exactly as on disk
    row: int  # number used in cite.row (see row_number)
    raw: str  # raw text of the row; a quote must be a substring of this
    kind: str  # speed_reading | dispatch_event | note | speech_cue
    source: str  # whose clock this is: CAM-07, dispatch, notes, bodycam
    time: Time = UNKNOWN_TIME
    fields: dict = field(default_factory=dict)


def row_number(index0: int) -> int:
    """The ONE place that defines the row-number convention (open decision O1).

    index0 is the 0-based position among DATA rows: CSV marker lines, headers
    and blank lines are not counted; dispatch counts events in array order;
    VTT counts cues in file order. Result is 1-based.
    """
    return index0 + 1
