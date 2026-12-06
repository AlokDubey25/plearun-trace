# Verified Findings: Plearun take-home

Checks each claim in an incident report against four record files and answers
`match`, `conflict`, `not_settled` or `not_checkable`. Every match or conflict cites a
file and row and quotes text copied exactly from that row. Standard library only, no network, no LLM.

    python3 plearun_cli.py REPORT RECORDS_DIR > findings.json    # add --explain --clocks for reasoning on stderr
    make test                                                   # 163 tests, offline

Tested on Python 3.13 and 3.14. `findings.json` is the output for the sample.

## How it works
1. **Load** (`loaders.py`): file type is decided by content, not name. Every row keeps its raw text.
2. **Time** (`timeutil.py`): every timestamp becomes seconds; assumptions (timezone, date) are flagged.
3. **Clocks** (`clocks.py`): the same event (911 call, dispatched, on scene, stop) in two sources gives an offset. A source is aligned only if at least 2 different events agree; otherwise it stays unaligned.
4. **Claims** (`claims.py`): the report is split into atomic claims, each an exact substring of the report.
5. **Decide** (`decide.py`): one outcome per claim; the default is `not_settled`.
6. **Emit** (`emit.py`): the only code that creates a finding. If the quote is not an exact substring of the cited row, the finding becomes `not_settled`.

## Three hardest decisions
- **When a conflict is allowed.** Only with an aligned clock, a gap over twice the allowed one, and at least 2 other time claims agreeing cleanly with aligned records (so the whole report is not just on another clock). A false conflict costs more than several `not_settled`.
- **Refusing to align.** One shared event gives an offset but no way to check it. In the sample, bodycam and notes share two events whose offsets differ by 298 s, so nothing is aligned.
- **Statements are not clock readings.** A spoken or written "58 in a 45" or "about 21:16" can support a `match` but never a `conflict`. This lets the officer partly corroborate himself.

## What it gets wrong
- **Cameras never align.** They share only one event type (speed 0), below the 2 needed. On the sample no clock aligns, so claims that look close at face value (the 911 call) stay `not_settled`.
- Events are found by fixed keywords; unusual wording is missed. Counts, colours and places are not checked.
- Row numbers are 1-based data rows (a guess). Tolerances (60 s, 180 s "about", factor 2) are judgement, not calibrated.

## What would break first on real records
Repeated events per source (the one-row-per-event rule then drops them and nothing aligns), notes that cross midnight or a daylight-saving change, and free-text notes with no standard phrasing.

## Tools used and how
- **Claude (Anthropic), chat and agent sessions:** explained the task, drafted the plan, code and tests, fixed bugs in its own drafts (for example three slow regexes), and ran a mutation check (11 safety rules broken on purpose, all caught).
- **Me:** chose the scope (rule-based, offline, no LLM path), ran the tests after each phase, and checked each sample finding with `--explain --clocks`. I fixed three problems in my repository: an outdated `claims.py`, an emptied `findings.json`, and a test that failed on Windows line endings.
- No other tools. No AI runs when the tool runs.
