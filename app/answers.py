"""Answering "What are the payment terms?" for one supplier.

Only the current row in `documents` is ever read, which is the latest revision
of each document. Withdrawn documents and documents whose latest revision the
reader cannot see are filtered out in SQL, so there is no path that falls back
to an older revision.
"""

import re

import psycopg

from app.auth import Credential
from app.validation import normalize_supplier

# The whole line (ignoring surrounding whitespace) must be exactly this form.
# [0-9] rather than \d so that non-ASCII digits do not count.
TERMS_LINE = re.compile(r"Payment terms: net ([0-9]+) days\.")
LINE_BREAK = re.compile(r"\r\n|\r|\n")


def supporting_lines(excerpt: str) -> list[tuple[str, int]]:
    """Return (line, net_days) for each line that states payment terms."""
    found = []
    for line in LINE_BREAK.split(excerpt):
        match = TERMS_LINE.fullmatch(line.strip())
        if match:
            days = int(match.group(1))
            if days > 0:
                found.append((line, days))
    return found


def answer_payment_terms(conn: psycopg.Connection, cred: Credential, supplier: str) -> dict:
    rows = conn.execute(
        """
        SELECT document_id, revision, excerpt
        FROM documents
        WHERE company_id = %s
          AND supplier_key = %s
          AND NOT withdrawn
          AND visibility = ANY(%s)
        ORDER BY document_id
        """,
        (cred.company_id, normalize_supplier(supplier), list(cred.visible_levels)),
    ).fetchall()

    citations = []
    for document_id, revision, excerpt in rows:
        for line, days in supporting_lines(excerpt):
            citations.append({"document_id": document_id, "revision": revision, "line": line, "net_days": days})

    values = {c["net_days"] for c in citations}
    if not citations:
        status, net_days = "insufficient_evidence", None
    elif len(values) == 1:
        status, net_days = "answered", values.pop()
    else:
        status, net_days = "conflicting_evidence", None

    return {
        "status": status,
        "supplier": supplier,
        "question": "What are the payment terms?",
        "net_days": net_days,
        "citations": citations,
    }
