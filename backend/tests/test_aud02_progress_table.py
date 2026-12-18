"""AUD-02: a daily progress note stays in the table it was made for.

Permission to edit or approve a note is decided from the draft as SAVED (nurses sign the nurse table; the doctors'
table needs a Senior). The content sent with an edit or an approval used to replace the saved content, including
its `role` and `format`, so a nurse could sign a note into the doctors' table, which also raises investigation
requests. The table and format a note was made with are now fixed.
"""

from __future__ import annotations

from .helpers import JUNIOR, NURSE, SENIOR, FakeMediBytesHTTP, user
from .test_progress_notes import _draft

ORDER_TEXT = ("Leg swelling better", "Get CT abdomen and repeat CBC tomorrow")  # a doctor's note raises requests from this


def _raised(client):
    return [r for r in client.get("/api/investigation-requests").json()["requests"] if r["status"] == "requested"]


def _signed_role(response) -> tuple[str, str]:
    event = response.json()["event"]
    return event["type"], (event["payload"] or {}).get("role")


def _nurse_draft(client, fake):
    return _draft(client, fake, role="nurse", headers=user(NURSE), texts=ORDER_TEXT)


# --- the bypass --------------------------------------------------------------------------------------

def test_a_nurse_cannot_sign_her_note_into_the_doctors_table(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _nurse_draft(client, fake)
    sent = {"content": {**draft["content"], "role": "doctor"}}
    signed = client.post(f"/api/drafts/{draft['id']}/approve", json=sent, headers=user(NURSE))
    assert signed.status_code in (200, 400, 403), signed.text
    if signed.status_code == 200:
        assert _signed_role(signed) == ("nurse_progress_note", "nurse")  # still her own table
    entries = client.get("/api/progress-notes", headers=user(SENIOR)).json()["entries"]
    assert all(row["role"] != "doctor" for row in entries)
    assert _raised(client) == []  # a doctor-table note would have raised a CT and a CBC request


def test_a_missing_role_does_not_fall_into_the_doctors_table(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _nurse_draft(client, fake)
    sent = {"content": {**draft["content"], "role": None}}
    signed = client.post(f"/api/drafts/{draft['id']}/approve", json=sent, headers=user(NURSE))
    assert signed.status_code in (200, 400, 403), signed.text
    if signed.status_code == 200:
        assert _signed_role(signed) == ("nurse_progress_note", "nurse")
    assert _raised(client) == []


def test_a_nurse_cannot_change_the_format_to_leave_the_progress_table_rules(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _nurse_draft(client, fake)
    legacy = {
        "format": "progress_v1", "role": "nurse",
        "exam": {"general": {"text": "Alert, comfortable", "human_authored": True}},
        "plan": {"text": "Get CT abdomen", "human_authored": True},
        "notes": draft["content"]["notes"],
    }
    signed = client.post(f"/api/drafts/{draft['id']}/approve", json={"content": legacy}, headers=user(NURSE))
    assert signed.status_code in (200, 400, 403, 422), signed.text
    if signed.status_code == 200:
        assert _signed_role(signed) == ("nurse_progress_note", "nurse")
    assert _raised(client) == []


def test_editing_cannot_move_a_note_to_another_table(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _nurse_draft(client, fake)
    for changed in ({"role": "doctor"}, {"role": None}, {"format": "progress_v1"}):
        edited = client.patch(f"/api/drafts/{draft['id']}", json={"content": {**draft["content"], **changed}}, headers=user(NURSE))
        assert edited.status_code in (200, 400, 403), edited.text
        if edited.status_code == 200:
            assert edited.json()["content"]["role"] == "nurse" and edited.json()["content"]["format"] == "progress_v2"


def test_a_doctor_note_edited_to_have_no_role_still_needs_a_senior(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake, role="doctor", headers=user(JUNIOR), texts=ORDER_TEXT)
    edited = client.patch(f"/api/drafts/{draft['id']}", json={"content": {**draft["content"], "role": None}}, headers=user(JUNIOR))
    assert edited.status_code in (200, 400, 403), edited.text
    refused = client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=user(NURSE))
    assert refused.status_code == 403, refused.text
    assert _raised(client) == []


def test_a_doctor_table_draft_is_refused_to_a_nurse(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake, role="doctor", headers=user(JUNIOR), texts=ORDER_TEXT)
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=user(NURSE)).status_code == 403
    seen = client.get(f"/api/drafts/{draft['id']}", headers=user(NURSE)).json()
    assert "approve" not in seen["allowed_steps"]


# --- what must keep working --------------------------------------------------------------------------

def test_a_nurse_still_signs_her_own_note_with_or_without_sending_the_content(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    first = _nurse_draft(client, fake)
    signed = client.post(f"/api/drafts/{first['id']}/approve", json={}, headers=user(NURSE))
    assert signed.status_code == 200, signed.text
    assert _signed_role(signed) == ("nurse_progress_note", "nurse")

    second = _draft(client, fake, role="nurse", headers=user(NURSE), texts=("Slept well",))
    edited = {**second["content"], "notes": [{**second["content"]["notes"][0], "text": "Slept well, no complaints"}]}
    signed = client.post(f"/api/drafts/{second['id']}/approve", json={"content": edited}, headers=user(NURSE))
    assert signed.status_code == 200, signed.text
    assert _signed_role(signed) == ("nurse_progress_note", "nurse")


def test_a_senior_still_signs_the_doctors_table_and_a_doctor_note_raises_its_requests(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake, role="doctor", headers=user(JUNIOR), texts=ORDER_TEXT)
    signed = client.post(f"/api/drafts/{draft['id']}/approve", json={}, headers=user(SENIOR))
    assert signed.status_code == 200, signed.text
    assert _signed_role(signed) == ("progress_note", "doctor")
    assert {r["study"] for r in _raised(client)} == {"CT abdomen", "Complete blood count"}


def test_a_junior_still_edits_a_doctor_note_without_changing_its_table(client, monkeypatch):
    fake = FakeMediBytesHTTP().install(monkeypatch)
    draft = _draft(client, fake, role="doctor", headers=user(JUNIOR), texts=("Afebrile",))
    notes = [{**draft["content"]["notes"][0], "text": "Afebrile, eating well"}]
    edited = client.patch(f"/api/drafts/{draft['id']}", json={"content": {**draft["content"], "notes": notes}}, headers=user(JUNIOR))
    assert edited.status_code == 200, edited.text
    assert edited.json()["content"]["role"] == "doctor"
    assert edited.json()["content"]["notes"][0]["text"] == "Afebrile, eating well"
