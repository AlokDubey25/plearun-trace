# Verified Findings: Plearun take-home

Checks each claim in an incident report against machine records and answers
`match`, `conflict`, `not_settled` or `not_checkable`, with a cited row and an
exact quote for every match or conflict. Standard library only, no network, no LLM.

    python3 plearun_cli.py REPORT RECORDS_DIR > findings.json   # add --explain --clocks for reasoning on stderr
    make test                                                   # offline, about 8 seconds

Tested on Python 3.13. `findings.json` is the output for the sample.

## How it works
1. **Load** (`loaders.py`): file type is decided by content, not name. BOM, marker lines, Windows-1252, three timestamp formats and overlapping cues are handled. Every row keeps its raw text.
2. **Time** (`timeutil.py`): every timestamp becomes seconds, and anything assumed (timezone, date) is flagged.
3. **Clocks** (`clocks.py`): the same event (911 call, dispatched, on scene, stop) seen in two sources gives an offset. A source is aligned only if at least 2 different events agree; otherwise it stays unaligned.
4. **Claims** (`claims.py`): the report is split into atomic claims, each an exact substring of the report.
5. **Decide** (`decide.py`): one outcome per claim, conservative by default.
6. **Emit** (`emit.py`): the only code that creates a finding. A quote must be an exact substring of the cited row's raw text, or the finding becomes `not_settled`.

## Three hardest decisions
- **When is a conflict allowed.** Only from an aligned clock, with a gap over twice the allowed one, no record that could explain it, and at least 2 other time claims agreeing cleanly with aligned records (otherwise every record might simply be shifted). Statements and speed-0 camera readings can never cause a conflict.
- **Refusing to align.** One shared event is not an offset. I preferred `not_settled` to a guessed offset, because a false conflict costs more than several unsettled findings.
- **Statements are not clock readings.** A spoken or written "58 in a 45" or "about 21:16" can support a `match` without alignment, but never a `conflict`. This means the officer can partly corroborate himself.

## What it gets wrong
- **Cameras are never aligned.** A camera only gives one kind of shared event (speed 0), below the 2 needed, so camera readings are rarely used and many time claims stay `not_settled`. On the sample, no clock aligns.
- Events are found by fixed keywords, so unusual wording is missed (safe: fewer anchors). A planted note that looks genuine can create a statement match; two rows for one event cancel it.
- Counts, colours and locations are not checked. Speed and zone are one claim.
- Row numbers count data rows (marker line and header excluded); this is a guess. Tolerances (60 s exact, 180 s "about", factor 2) are judgment, not calibrated.

## What would break first on real records
Many vehicles or repeated events per source (the one-row-per-event rule then drops them and nothing aligns); notes written across midnight or a daylight-saving change; free-text notes with no standard phrasing.

## Tools used and how
- **Claude (chat and agent sessions, Anthropic)**: explained the assignment, wrote the plan, drafted all code in `plearun/` and `tests/`, found and fixed bugs in its own drafts (for example three quadratic-time regexes), and ran a mutation check (broke 11 safety rules on purpose; the tests caught all). Working notes are in `AI_LOG.md`.
- [Alok: add here what you personally decided, read and changed before submitting.]
- No other tools. No AI is used when the tool runs.
