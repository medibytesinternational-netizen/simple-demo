# AUD-10 remediation report: lab alert rules

Date: 2026-12-16. Branch: `feat/admin-tabs`. Nothing committed or pushed.

## What was wrong
Two places read lab numbers, and both guessed or failed on results that carry a sign.
- **Metformin / eGFR rule (R1)** did `float(value)`. A reported "<15" (the usual way a lab writes a very low eGFR) failed
  to convert, so the rule stayed silent. The patient with the most dangerous eGFR was the one who got no alert.
- **Lab flag on uploaded reports** (`_lab_flag` in `routes/documents.py`) stripped the `<`/`>` and treated the number as
  exact. "<10" against 0.7-1.3 became "high" (it could be 0.2, which is low, or 0.9, which is normal). It also dropped
  minus signs (a range of "-2 to 2" became 2 to 2), accepted "nan" and "inf", and read ">=90" as ">90".
These flags feed investigations, referrals, the discharge form and the rules, so a wrong flag spreads.

## What changed
- New `backend/app/services/lab_values.py`: reads a result and a range as intervals of numbers and gives an answer only when
  the whole interval is on one side.
  - `lab_flag(value, reference)`: "normal" if the whole result lies inside the range, "low" / "high" if all of it lies
    below / above, otherwise "unknown". Ordinary numbers, one-sided ranges ("> 90", "< 5") and two-sided ranges give the
    same answer as before. "nan", "inf", empty, backwards ranges ("10-1") and junk ("<<5") are "unknown".
  - `certainly_below(value, limit)`: true for 12, "<15", "<29", "<30"; false for 30, "<45", "<=30", ">10".
- `routes/documents.py::_lab_flag` keeps its name and now calls `lab_flag`.
- `services/rules.py` R1 now uses `certainly_below(value, 30)`. The threshold (30), the finding, severity and advice are
  unchanged. The message shows the number as before ("22") or the reported text for a censored result ("<15").
- Rule you chose: read the sign and decide only when certain. A censored result is never turned into its limit.

## Tests
- New `backend/tests/test_aud10_lab_values.py` (about 226 cases):
  - 165 ordinary value x range pairs compared with a copy of the old routine: identical.
  - censored results, signed values and ranges, non-numbers, backwards range, the ">=90" edge.
  - R1 through `_findings`: fires for 29, 15, "<15", "<29", "<30", "<10", "≤20", "<=29"; stays quiet for 30, 60, "<45",
    "<=30", ">10", "nan", "inf", empty, None; message wording; needs metformin.
  - Before the fix **21 failed** (e.g. "<15" gave no R1 finding, "<10" gave "high", "nan" gave a flag); after it all pass.
- Related suites (alerts, documents, auto-commit labs, f10, f11, fix20/23, prd regressions, insights, s17, AUD-01 to 09):
  **566 passed, 3 skipped, 0 failed**.
- Full SQLite suite: **1640 passed, 60 skipped, 0 failed**.

## Behaviour changes to know about
1. "<x" / ">x" results can now be "unknown" where they used to be a confident high/low. "Unknown" is the existing honest answer.
2. ">=90" and "<=90" with a result of exactly 90 are now "normal" (before: ">=90" read as ">90", so "low").
3. Signed ranges now read the sign ("-2 to 2", "-2--1").
4. "nan" and "inf" are not numbers.
5. Exponent forms ("1e2") and a leading "+" in a result are no longer read as numbers (they were by Python's `float`). They now
   give "unknown". I did not check every OCR sample for these forms.

## Left alone (listed, not changed)
- `routes/common.py::_document_to_labs` is a second copy of the old flag logic. Nothing calls it (grepped the whole tree,
  including tests). I did not delete it; say the word and it goes.
- R1 finds the eGFR only when the lab name is exactly "eGFR" (case aside). Names like "Estimated GFR" or "GFR" are not
  matched. Which names count is clinical vocabulary, so I did not add any. Tell me the list if you want them.
- R3 (unreviewed abnormal result) reads the stored flag, not the number, so it gets the corrected flags from uploads without a code change. No other rule in `rules.py` reads a lab value.
- Only the SQLite suite was run; there is no SQL in this change.
