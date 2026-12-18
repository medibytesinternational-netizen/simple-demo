"""Check the audit trail, or sign a checkpoint of it (``python -m app.audit_verify``, from backend/).

    python -m app.audit_verify                          # verify the whole hash chain
    python -m app.audit_verify --export FILE            # verify, then write a signed checkpoint to FILE
    python -m app.audit_verify --checkpoint FILE        # verify, and check the chain still contains FILE's head

Signing and checking a checkpoint need AUDIT_CHECKPOINT_KEY in the environment. Keep the checkpoint files,
and the key, somewhere other than this server (a checkpoint stored next to the database proves nothing the
database's owner could not rewrite). Exit status: 0 verified, 1 a problem was found, 2 could not run.
Nothing here changes the database. The same check is the Admin-only GET /api/audit/verify.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .audit_chain import make_checkpoint, verify_checkpoint, verify_chain
from .db import SessionLocal


def main(argv: list[str]) -> int:
    export = checkpoint = None
    args = list(argv)
    try:
        while args:
            flag = args.pop(0)
            if flag == "--export":
                export = Path(args.pop(0))
            elif flag == "--checkpoint":
                checkpoint = Path(args.pop(0))
            else:
                raise ValueError(flag)
    except (IndexError, ValueError):
        print(__doc__, file=sys.stderr)
        return 2
    with SessionLocal() as db:
        try:
            if checkpoint:
                report = verify_checkpoint(db, json.loads(checkpoint.read_text(encoding="utf-8")))
            else:
                report = verify_chain(db)
            signed = make_checkpoint(db) if export and report["ok"] else None
        except (ValueError, OSError) as exc:  # no key, unreadable checkpoint, nothing to sign
            print(f"Could not finish: {exc}", file=sys.stderr)
            return 2
    print(f"Hospital {report['hospital']}: {report['chained_entries']} chained entries, "
          f"{report['legacy_entries']} legacy (unchained) entries; audit protection: {report['enforcement']}.")
    for problem in report["problems"]:
        print(f"  BROKEN at entry {problem['seq']}: {problem['code']} - {problem['detail']}")
    for problem in report.get("checkpoint", {}).get("problems", []):
        print(f"  CHECKPOINT: {problem}")
    if signed:
        export.write_text(json.dumps(signed, indent=2) + "\n", encoding="utf-8")
        print(f"Signed checkpoint written to {export}: store it away from this server.")
    print("VERIFIED" if report["ok"] else "NOT VERIFIED")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
