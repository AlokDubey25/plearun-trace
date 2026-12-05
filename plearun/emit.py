"""The ONLY place a finding is created (blueprint task T7).

Rule 1 of the assignment is enforced here, in code, for every finding:
a `match` or `conflict` is written only if its quote is a non-empty exact
substring of the raw text of the cited row. Otherwise it becomes `not_settled`
with no cite and no quote.
"""
from __future__ import annotations

import json

FINDINGS = ("match", "conflict", "not_settled", "not_checkable")


def verify_quote(row, quote) -> bool:
    return bool(row is not None and isinstance(quote, str) and quote.strip() and quote in row.raw)


def make_finding(claim_text: str, finding: str, row=None, quote=None) -> tuple:
    """Return (finding_dict, note). note is "" unless something was downgraded."""
    if finding not in FINDINGS:
        return {"claim": claim_text, "finding": "not_settled"}, f"unknown finding {finding!r}"
    if finding in ("match", "conflict"):
        if not verify_quote(row, quote):
            return {"claim": claim_text, "finding": "not_settled"}, "downgraded: quote is not in the cited row"
        if not (isinstance(row.file, str) and row.file and isinstance(row.row, int) and row.row >= 1):
            return {"claim": claim_text, "finding": "not_settled"}, "downgraded: bad citation"
        return (
            {"claim": claim_text, "finding": finding, "cite": {"file": row.file, "row": row.row}, "quote": quote},
            "",
        )
    return {"claim": claim_text, "finding": finding}, ""


def dumps(findings: list) -> str:
    """Stdout payload. ASCII-safe so the output survives any terminal encoding."""
    return json.dumps({"findings": findings}, ensure_ascii=True, indent=1)
