"""Plearun take-home CLI.

Usage: python3 plearun_cli.py REPORT RECORDS_DIR [--clocks] [--explain] > findings.json

Pipeline: load records -> estimate clocks -> extract claims -> decide -> emit.
stdout is only the findings JSON. Everything else goes to stderr:
  --clocks    the clock report
  --explain   one line of reasoning per finding
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from plearun.claims import extract_claims  # noqa: E402
from plearun.clocks import ClockReport, estimate_clocks  # noqa: E402
from plearun.decide import Decision, decide_all  # noqa: E402
from plearun.emit import dumps, make_finding  # noqa: E402
from plearun.loaders import decode_text, load_records  # noqa: E402
from plearun.timeutil import find_incident_date  # noqa: E402


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a for a in argv[1:] if a.startswith("--")}
    if len(args) != 2:
        print("usage: python3 plearun_cli.py REPORT RECORDS_DIR [--clocks] [--explain]", file=sys.stderr)
        return 2
    report_path, records_dir = args
    try:
        with open(report_path, "rb") as fh:
            report_text = decode_text(fh.read())
    except OSError as exc:
        print(f"cannot read report: {exc}", file=sys.stderr)
        return 2

    incident_date = find_incident_date(report_text)
    records = load_records(records_dir, incident_date)
    for warning in records.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    try:
        clocks = estimate_clocks(records.rows)
    except Exception as exc:  # never crash: with no clocks, every time comparison becomes not_settled
        print(f"warning: clock estimation failed ({type(exc).__name__}: {exc}); no clock aligned", file=sys.stderr)
        clocks = ClockReport(reference=None)
    if "--clocks" in flags:
        print(clocks.format(), file=sys.stderr)

    claims = extract_claims(report_text, incident_date, records.hint_tz_s)
    try:
        decisions = decide_all(claims, records.rows, clocks, incident_date, records.hint_tz_s)
    except Exception as exc:  # last resort: say "not settled" for everything rather than crash or guess
        print(f"warning: decision step failed ({type(exc).__name__}: {exc}); all claims not settled", file=sys.stderr)
        decisions = [Decision(c, "not_checkable" if c.type == "uncheckable" else "not_settled",
                              reason="decision step failed") for c in claims]
    findings = []
    for d in decisions:
        finding, note = make_finding(d.claim.text, d.finding, d.row, d.quote)  # the only way a finding is made
        findings.append(finding)
        if "--explain" in flags:
            print(f"[{finding['finding']}] {d.claim.text}\n    {note or d.reason}", file=sys.stderr)
    print(dumps(findings))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
