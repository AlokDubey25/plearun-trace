"""Load the four record formats into Row objects (blueprint task T2).

this loader as so every format turns into the same Row shape without
crashing on messy input or letting file extensions trick us.

Rules every loader follows:
  * `raw` keeps the untouched text of the row so quotes stay exact substrings.
  * Bad files or broken rows become warnings instead of crashing the run.
  * I detect file type from content, never from the filename.
  * Record text stays plain data—nothing here acts on what a record says.
"""
from __future__ import annotations

import csv
import json
import os
import re
from dataclasses import dataclass, field

from .models import Row, Time, row_number
from .timeutil import detect_tz_seconds, parse_time

# --------------------------------------------------------------------------
# text helpers — decode bytes and split lines without surprise splits
# --------------------------------------------------------------------------


def decode_text(data: bytes) -> str:
    """Decode bytes with UTF-8 (stripping BOM), UTF-16 BOM, or cp1252 fallback."""
    # Check BOMs first so we pick the right encoding without guessing later.
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # Fall back to Windows-1252 for legacy logs instead of failing.
        return data.decode("cp1252", errors="replace")


def split_lines(text: str) -> list[str]:
    """Split only on CRLF, LF, or CR so str.splitlines edge chars don't split."""
    return re.split(r"\r\n|\n|\r", text)


@dataclass
class Context:
    hint_date: object = None  # Incident date hint for bare clock times, or None
    hint_tz_s: int | None = None  # Assumed UTC offset (seconds) when tz is missing


@dataclass
class Records:
    rows: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    files: dict = field(default_factory=dict)  # File name -> detected kind


# --------------------------------------------------------------------------
# CSV with raw-line tracking (camera log, notes)
# --------------------------------------------------------------------------


class _LineFeeder:
    """Feed lines to csv.reader and track consumed line count for raw text."""

    def __init__(self, lines):
        self.lines, self.pos = lines, 0

    def __iter__(self):
        return self

    def __next__(self):
        if self.pos >= len(self.lines):
            raise StopIteration
        line = self.lines[self.pos]
        self.pos += 1
        # Append '\n' for csv.reader while keeping original lines untouched in self.lines.
        return line + "\n"


def _read_csv(text: str):
    """Parse header and records while keeping raw multi-line text per record.

    Skip leading blank or '#' marker lines before the header, normalize
    column names, and ignore blank data rows. Return (None, []) if headerless.
    """
    lines = split_lines(text)
    i = 0
    while i < len(lines) and (not lines[i].strip() or lines[i].lstrip().startswith("#")):
        i += 1
    if i >= len(lines):
        return None, []
    header = next(csv.reader([lines[i]]))
    names = [h.strip().lower() for h in header]
    feeder = _LineFeeder(lines[i + 1 :])
    out, start = [], 0
    for rec in csv.reader(feeder):
        end = feeder.pos
        # Join exact consumed lines so multi-line quoted values keep their raw text.
        raw = "\n".join(feeder.lines[start:end])
        start = end
        if not rec or not "".join(rec).strip():
            continue  # Skip empty rows without advancing data-row numbering
        out.append((raw, rec))
    return names, out


def _col(names, *aliases):
    """Find the first matching column index across candidate alias names."""
    for alias in aliases:
        if alias in names:
            return names.index(alias)
    return None


def _get(rec, idx):
    """Return trimmed cell text at idx, or None if missing or blank."""
    if idx is None or idx >= len(rec):
        return None
    value = rec[idx].strip()
    return value or None


_NUM = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(?:mph)?\s*$", re.I)


def _number(value):
    """Parse speed/zone values like '58' or '58 mph' into a bounded number."""
    if value is None:
        return None
    m = _NUM.match(value)
    if not m:
        return None
    x = float(m.group(1))
    # Reject out-of-range values as non-numbers rather than trusting bad readings.
    if x < 0 or x > 400:
        return None
    return int(x) if x == int(x) else x


def load_camera(file: str, text: str, ctx: Context) -> list:
    """Load camera CSV rows into speed_reading Row objects."""
    names, records = _read_csv(text)
    if names is None:
        return []
    c_ts = _col(names, "timestamp", "time", "ts")
    c_dev = _col(names, "device", "camera", "cam")
    c_spd = _col(names, "speed_mph", "speed")
    c_zone = _col(names, "zone_mph", "zone", "limit")
    rows = []
    for i, (raw, rec) in enumerate(records):
        ts = _get(rec, c_ts)
        device = _get(rec, c_dev) or "camera"
        rows.append(
            Row(
                file=file,
                row=row_number(i),
                raw=raw,
                kind="speed_reading",
                source=device,
                time=parse_time(ts, ctx.hint_date, ctx.hint_tz_s),
                fields={
                    "device": device,
                    "timestamp": ts,
                    "speed_mph": _number(_get(rec, c_spd)),
                    "zone_mph": _number(_get(rec, c_zone)),
                },
            )
        )
    return rows


def load_notes(file: str, text: str, ctx: Context, source: str = "notes") -> list:
    """Load notes CSV rows into note Row objects."""
    names, records = _read_csv(text)
    if names is None:
        return []
    c_id = _col(names, "id")
    c_author = _col(names, "author", "officer", "by")
    c_note = _col(names, "note", "notes", "text", "comment")
    c_time = _col(names, "time", "timestamp", "logged")
    rows = []
    for i, (raw, rec) in enumerate(records):
        tstr = _get(rec, c_time)
        rows.append(
            Row(
                file=file,
                row=row_number(i),
                raw=raw,
                kind="note",
                source=source,
                time=parse_time(tstr, ctx.hint_date, ctx.hint_tz_s),
                fields={
                    "id": _get(rec, c_id),
                    "author": _get(rec, c_author),
                    "text": _get(rec, c_note) or "",
                    "time_str": tstr,
                },
            )
        )
    return rows


# --------------------------------------------------------------------------
# Dispatch JSON — slice raw object text via brace matching and dict order
# --------------------------------------------------------------------------

_TIME_KEYS = ("logged", "timestamp", "time", "ts", "at", "created")
_JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[{}]')


def _object_spans(text: str) -> list:
    """Return [start, end) spans for {...} objects in opening-brace order.

    Match quoted strings whole so braces inside strings don't corrupt depth.
    """
    spans, stack = [], []
    for m in _JSON_TOKEN.finditer(text):
        token = m.group()
        if token == "{":
            spans.append([m.start(), None])
            stack.append(len(spans) - 1)
        elif token == "}" and stack:
            spans[stack.pop()][1] = m.end()
    return spans


def _dicts_preorder(obj) -> list:
    """Collect every dict in parsed JSON in pre-order to match _object_spans."""
    out, stack = [], [obj]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            out.append(item)
            # Push children in reverse so popping visits them left-to-right.
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))
    return out


def _looks_like_events(lst) -> bool:
    """Check whether lst is a non-empty list of dicts with at least one time key."""
    return (
        isinstance(lst, list)
        and bool(lst)
        and all(isinstance(x, dict) for x in lst)
        and any(any(k in x for k in _TIME_KEYS) for x in lst)
    )


def _find_events(obj, depth=0):
    """Locate the event dict list inside nested JSON up to depth 5."""
    if _looks_like_events(obj):
        return obj
    if depth >= 5:
        return None
    if isinstance(obj, dict) and _looks_like_events(obj.get("events")):
        return obj["events"]
    children = obj.values() if isinstance(obj, dict) else obj if isinstance(obj, list) else ()
    for child in children:
        found = _find_events(child, depth + 1)
        if found is not None:
            return found
    return None


def load_dispatch(file: str, text: str, ctx: Context, warnings: list, source: str = "dispatch") -> list:
    """Load dispatch events from JSON into dispatch_event Row objects."""
    data = json.loads(text)
    events = _find_events(data)
    if events is None:
        warnings.append(f"{file}: no list of events found")
        return []
    dicts = _dicts_preorder(data)
    spans = _object_spans(text)
    # Only slice raw text directly when brace spans and parsed dicts line up 1-to-1.
    spans_ok = len(spans) == len(dicts) and all(s[1] is not None for s in spans)
    index_of = {id(d): k for k, d in enumerate(dicts)}
    if not spans_ok:
        warnings.append(f"{file}: could not recover raw text of events; using re-serialised JSON")
    rows = []
    for i, ev in enumerate(events):
        if spans_ok:
            a, b = spans[index_of[id(ev)]]
            raw = text[a:b]
        else:
            raw = json.dumps(ev, ensure_ascii=False)
        tkey = next((k for k in _TIME_KEYS if k in ev), None)
        fields = dict(ev)
        fields["type"] = ev.get("type") if isinstance(ev.get("type"), str) else None
        rows.append(
            Row(
                file=file,
                row=row_number(i),
                raw=raw,
                kind="dispatch_event",
                source=source,
                time=parse_time(ev.get(tkey) if tkey else None, ctx.hint_date, ctx.hint_tz_s),
                fields=fields,
            )
        )
    return rows


# --------------------------------------------------------------------------
# WebVTT transcript — parse cues while tolerating overlaps and out-of-order text
# --------------------------------------------------------------------------

_VTT_TS = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})$")
_VTT_TIMING = re.compile(r"^\s*(\S+)\s+-->\s+(\S+)")
_VTT_TAG = re.compile(r"<[^>]*>")
_SPEAKER = re.compile(r"^(?:\[[^\]]*\]\s*)*([A-Za-z][^:\[\]]{0,40}):\s*(.*)$")


def _vtt_seconds(token: str):
    """Parse a VTT timestamp token into relative seconds, or None if invalid."""
    m = _VTT_TS.match(token)
    if not m:
        return None
    h, mi, s, ms = int(m.group(1) or 0), int(m.group(2)), int(m.group(3)), m.group(4)
    if mi > 59 or s > 59:
        return None
    # Pad sub-second digits on the right so '.5' becomes 500 ms, not 5 ms.
    return h * 3600 + mi * 60 + s + int(ms.ljust(3, "0")) / 1000


def load_vtt(file: str, text: str, ctx: Context, warnings: list, source: str = "bodycam") -> list:
    """Load WebVTT cue blocks into speech_cue Row objects."""
    lines = split_lines(text)
    blocks, current = [], []
    for line in lines:
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    if not blocks or not blocks[0][0].lstrip().startswith("WEBVTT"):
        warnings.append(f"{file}: missing WEBVTT header")
        return []
    rows, skipped = [], 0
    for block in blocks[1:]:
        if block[0].split(" ")[0] in ("NOTE", "STYLE", "REGION"):
            continue
        t_idx = next((k for k, ln in enumerate(block) if "-->" in ln), None)
        if t_idx is None:
            continue
        m = _VTT_TIMING.match(block[t_idx])
        start = _vtt_seconds(m.group(1)) if m else None
        end = _vtt_seconds(m.group(2)) if m else None
        if start is None or end is None:
            skipped += 1
            continue
        payload = " ".join(ln.strip() for ln in block[t_idx + 1 :])
        # Strip inline VTT tags before parsing speaker prefixes so tags don't leak.
        clean = _VTT_TAG.sub("", payload).strip()
        sp = _SPEAKER.match(clean)
        rows.append(
            Row(
                file=file,
                row=row_number(len(rows)),
                raw="\n".join(block),
                kind="speech_cue",
                source=source,
                time=Time(start, "relative", 0.001, ()),
                fields={
                    "start": start,
                    "end": end,
                    "text": clean,
                    "speaker": sp.group(1).strip() if sp else None,
                    "speech": sp.group(2).strip() if sp else clean,
                },
            )
        )
    if skipped:
        warnings.append(f"{file}: skipped {skipped} cue(s) with bad timing")
    return rows


# --------------------------------------------------------------------------
# Directory loading — sniff format from content and isolate per-file failures
# --------------------------------------------------------------------------


def sniff(text: str) -> str:
    """Detect format ('vtt' | 'json' | 'camera' | 'notes' | 'unknown') from content."""
    head = text.lstrip()
    if head.startswith("WEBVTT"):
        return "vtt"
    if head[:1] in ("{", "["):
        return "json"
    # Sample the first 20k chars so huge CSVs don't slow down format sniffing.
    names, _ = _read_csv(text[:20000] if len(text) > 20000 else text)
    if names:
        has = set(names)
        if ("timestamp" in has or "time" in has) and any(n.startswith("speed") for n in has):
            return "camera"
        if has & {"note", "notes"}:
            return "notes"
    return "unknown"


def _unique(label: str, taken: set, stem: str) -> str:
    """Return label if unused, or qualify with ':stem' to keep source names distinct."""
    name = label if label not in taken else f"{label}:{stem}"
    taken.add(name)
    return name


def load_records(records_dir: str, hint_date=None) -> Records:
    """Load readable files in records_dir while recording warnings for bad items."""
    result = Records()
    try:
        entries = sorted(e for e in os.listdir(records_dir) if not e.startswith("."))
    except OSError as exc:
        result.warnings.append(f"cannot read records directory: {exc}")
        return result
    texts = {}
    for name in entries:
        path = os.path.join(records_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as fh:
                texts[name] = decode_text(fh.read())
        except OSError as exc:
            result.warnings.append(f"{name}: unreadable ({exc})")
    ctx = Context(hint_date=hint_date, hint_tz_s=detect_tz_seconds(texts.values()))
    taken: set = set()
    for name, text in texts.items():
        kind = sniff(text)
        result.files[name] = kind
        stem = os.path.splitext(name)[0]
        try:
            if kind == "camera":
                result.rows += load_camera(name, text, ctx)
            elif kind == "notes":
                result.rows += load_notes(name, text, ctx, _unique("notes", taken, stem))
            elif kind == "json":
                result.rows += load_dispatch(name, text, ctx, result.warnings, _unique("dispatch", taken, stem))
            elif kind == "vtt":
                label = "bodycam" if "bodycam" in stem.lower() else f"vtt:{stem}"
                result.rows += load_vtt(name, text, ctx, result.warnings, _unique(label, taken, stem))
            else:
                result.warnings.append(f"{name}: unrecognised file type, skipped")
        except Exception as exc:  # Keep one broken file from aborting the rest
            result.warnings.append(f"{name}: failed to load as {kind} ({type(exc).__name__}: {exc})")
    return result