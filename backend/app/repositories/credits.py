"""The hospital's AI-credit account and its ledger. The prices, the messages and what a charge means stay in
services/credits.py; this holds only how the rows are read and changed."""

from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import CreditAccount, CreditEntry
from .base import in_this_hospital

ACCOUNT_ID = "default"


class CreditRepository:
    def __init__(self, db: Session):
        self.db = db

    def account(self, default_pack: int) -> CreditAccount:
        """The hospital's account, created with a full pack the first time it is needed."""
        account = self.db.get(CreditAccount, ACCOUNT_ID)
        if not account:
            account = CreditAccount(id=ACCOUNT_ID, pack_size=default_pack, balance=default_pack, updated_at=utcnow())
            self.db.add(account)
            self.db.flush()
        return account

    def spend(self, units: int) -> int | None:
        """Take ``units`` off the balance in one atomic statement and return the new balance, or None when the
        balance is too low (nothing changed). Two requests spending at once cannot both subtract from the same old
        balance. The cached account object is expired so the next read sees the new value."""
        balance = self.db.execute(
            update(CreditAccount).where(CreditAccount.id == ACCOUNT_ID, CreditAccount.balance >= units, *in_this_hospital(CreditAccount))
            .values(balance=CreditAccount.balance - units, updated_at=utcnow())
            .returning(CreditAccount.balance).execution_options(synchronize_session=False)
        ).scalar()
        account = self.db.get(CreditAccount, ACCOUNT_ID)
        if account is not None:
            self.db.expire(account)
        return balance

    def add(self, units: int) -> None:
        """Add a pack to the pack size and the balance in one atomic statement, so a charge made at the same time
        is kept (an account object read earlier would write back the old balance plus the pack)."""
        self.db.execute(
            update(CreditAccount).where(CreditAccount.id == ACCOUNT_ID, *in_this_hospital(CreditAccount))
            .values(pack_size=CreditAccount.pack_size + units, balance=CreditAccount.balance + units, updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        account = self.db.get(CreditAccount, ACCOUNT_ID)
        if account is not None:
            self.db.expire(account)

    def record(self, entry: CreditEntry) -> CreditEntry:
        self.db.add(entry)
        self.db.flush()
        return entry

    def recent(self, limit: int) -> list[CreditEntry]:
        return list(self.db.scalars(
            select(CreditEntry).where(*in_this_hospital(CreditEntry)).order_by(CreditEntry.created_at.desc()).limit(limit)))

    def clear_ledger(self) -> None:
        self.db.execute(delete(CreditEntry).where(*in_this_hospital(CreditEntry)))
