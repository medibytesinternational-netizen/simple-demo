"""Care-team assignments from the server (log-only pilot), until the clinical lead decides who assigns in the app:

    python -m app.care_team assign <user_id> patient|encounter|ward <target> --granted-by NAME
                                   [--kind primary|cross_cover] [--hours N] [--reason TEXT]
    python -m app.care_team revoke <assignment_id>

Audited. Assignments only matter while CARE_TEAM_MODE=log, which records would-be denials and refuses nobody.
"""

from __future__ import annotations

import argparse
import sys

from .db import SessionLocal, init_db
from .services import care_team


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.care_team")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("assign")
    add.add_argument("user_id")
    add.add_argument("scope", choices=care_team.SCOPES)
    add.add_argument("target")
    add.add_argument("--granted-by", required=True)
    add.add_argument("--kind", choices=care_team.KINDS, default="primary")
    add.add_argument("--hours", type=int)
    add.add_argument("--reason")
    rev = sub.add_parser("revoke")
    rev.add_argument("assignment_id")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 2
    init_db()
    with SessionLocal() as db:
        try:
            if args.command == "assign":
                row = care_team.assign(db, args.user_id, args.scope, args.target, granted_by=args.granted_by,
                                       kind=args.kind, hours=args.hours, reason=args.reason)
                print(f"Assignment {row.id} recorded.")
            elif not care_team.revoke(db, args.assignment_id):
                print("No such active assignment; nothing was changed.", file=sys.stderr)
                return 1
            else:
                print("Assignment revoked.")
        except care_team.CareTeamError as exc:
            print(f"{exc}; nothing was changed.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
