"""AUD-18: buying a pack adds to the balance in the database, so it cannot overwrite a charge made at the same time."""

from __future__ import annotations

import pytest

from app.db import SessionLocal
from app.models import CreditAccount
from app.repositories.credits import CreditRepository
from app.services import credits, identity

from .helpers import ADMIN, SENIOR, user


def _numbers():
    db = SessionLocal()
    try:
        account = db.get(CreditAccount, "default")
        return account.pack_size, account.balance
    finally:
        db.close()


def _charge_in_another_session():
    tokens = identity.set_context(ADMIN, "pat_ravi")
    db = SessionLocal()
    try:
        credits.charge(db, "voice_note", feature="F1")
        db.commit()
    finally:
        db.close()
        identity.reset_context(tokens)


def test_a_charge_made_after_the_pack_request_read_the_balance_is_not_lost(client, monkeypatch):
    pack_before, balance_before = _numbers()
    original = CreditRepository.account
    fired = []

    def account_then_a_charge_lands(self, default_pack):
        account = original(self, default_pack)
        if not fired:  # right after the pack request has read the balance, a 2-credit charge commits
            fired.append(True)
            _charge_in_another_session()
        return account

    monkeypatch.setattr(CreditRepository, "account", account_then_a_charge_lands)
    tokens = identity.set_context(ADMIN, "pat_ravi")
    db = SessionLocal()
    try:
        credits.add_pack(db, 5000)
        db.commit()
    finally:
        db.close()
        identity.reset_context(tokens)
    assert fired
    pack_after, balance_after = _numbers()
    assert balance_after == balance_before - credits.SCHEDULE["voice_note"] + 5000
    assert pack_after == pack_before + 5000


def test_the_status_it_returns_shows_the_new_numbers(client):
    pack_before, balance_before = _numbers()
    body = client.post("/api/credits/packs", json={"size": 15000}, headers=user(ADMIN)).json()
    assert body["balance"] == balance_before + 15000 and body["pack_size"] == pack_before + 15000


def test_ledger_and_charges_still_add_up(client):
    _, balance_before = _numbers()
    client.post("/api/credits/packs", json={"size": 5000}, headers=user(ADMIN))
    _charge_in_another_session()
    assert _numbers()[1] == balance_before + 5000 - credits.SCHEDULE["voice_note"]


def test_an_unknown_pack_size_is_still_refused(client):
    before = _numbers()
    response = client.post("/api/credits/packs", json={"size": 123}, headers=user(ADMIN))
    assert response.status_code == 400
    assert _numbers() == before


@pytest.mark.parametrize("who", [SENIOR])
def test_only_the_admin_may_buy_a_pack(client, who):
    assert client.post("/api/credits/packs", json={"size": 5000}, headers=user(who)).status_code == 403
