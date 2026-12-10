"""Small wording checks shared by the claim pack, the safety rules and the approval step. Imports nothing from the app,
so any of them can use it without an import cycle."""

from __future__ import annotations

import re

# The words just before a phrase negate it: "do not stop", "never to be held".
NEGATION_BEFORE_RE = re.compile(r"(?:\bnot|n't|\bnever|\bno)\s+(?:to\s+|be\s+)?$", re.IGNORECASE)
# The words just before a phrase report an earlier or denied record of it, not a statement made now:
# "previously recorded as", "was documented as", "never noted as", "formerly".
REPORTED_BEFORE_RE = re.compile(
    r"(?:(?:\b(?:previously|formerly|earlier|initially|once|was|were|had\s+been|not|never)|n't)\s+"
    r"(?:\w+\s+)?(?:recorded|documented|noted|listed|charted|stated|reported|coded)\s+(?:as\s+)?"
    r"|\b(?:previously|formerly)\s+)$",
    re.IGNORECASE,
)


def states_now(text: str, phrase: re.Pattern[str]) -> bool:
    """True when text makes the phrase as its own current statement: at least one match is neither negated nor a
    report of an earlier record. "No known allergies." is; "Previously recorded as no known allergies." is not."""
    for match in phrase.finditer(text):
        before = text[: match.start()]
        if not NEGATION_BEFORE_RE.search(before) and not REPORTED_BEFORE_RE.search(before):
            return True
    return False
