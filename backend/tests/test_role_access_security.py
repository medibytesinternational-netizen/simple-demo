"""Role access, signed in for real (cookie sessions, no X-User-Id): nothing a browser can change (a URL, a query
parameter, a body field, a header, stored state) gives a person another role's data or actions. The server's
session decides who is acting; the permission table (services/identity.py PERMISSIONS) decides what they may do."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.db import SessionLocal, utcnow
from app.models import Draft

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR
from .test_phase2_auth import CSRF, PASSWORD, browser, sign_in  # noqa: F401  (browser is a fixture)

EVERYONE = (ADMIN, SENIOR, JUNIOR, NURSE)
CLINICAL = (SENIOR, JUNIOR, NURSE)


def _signed_in(browser, who):
    page = browser()
    assert sign_in(page, who).status_code == 200
    return page


def _draft(feature: str) -> str:
    draft_id = f"drf_sec_{feature.lower()}"
    with SessionLocal() as db:
        db.merge(Draft(id=draft_id, feature=feature, patient_id="pat_ravi", encounter_id="enc_ipd_1", status="draft_ready",
                       content={}, schema_version="v1", prompt_version="v1", model="test", created_at=utcnow(), updated_at=utcnow()))
        db.commit()
    return draft_id


# (method, path, body): Admin-only reads and actions. Each clinical role gets 403; the Admin gets through.
ADMIN_ONLY = [
    ("GET", "/api/audit", None),
    ("GET", "/api/audit/verify", None),
    ("GET", "/api/insights/overview", None),
    ("GET", "/api/insights/doctors", None),
    ("GET", "/api/insights/credits", None),
    ("GET", "/api/alerts/quality", None),
    ("GET", "/api/revenue/leakage", None),
]


@pytest.mark.parametrize("method, path, body", ADMIN_ONLY, ids=[p for _, p, _ in ADMIN_ONLY])
def test_admin_only_apis_refuse_every_clinical_role_called_directly(browser, method, path, body):
    for who in CLINICAL:
        assert _signed_in(browser, who).request(method, path, json=body, headers=CSRF).status_code == 403, who
    assert _signed_in(browser, ADMIN).request(method, path, json=body, headers=CSRF).status_code == 200


def test_admin_only_writes_refuse_every_clinical_role(browser):
    for who in CLINICAL:
        page = _signed_in(browser, who)
        assert page.post("/api/credits/packs", json={"size": 1000}, headers=CSRF).status_code == 403, who
        assert page.post("/api/demo/reset?mode=rehearsal", headers=CSRF).status_code == 403, who
        assert page.post("/api/patients", json={"name": "X Y", "age": 30, "sex": "Male", "allergies": ["NKDA"]},
                         headers=CSRF).status_code == 403, who


def test_senior_only_approval_refuses_junior_nurse_and_admin(browser):
    draft_id = _draft("F2")
    for who in (JUNIOR, NURSE, ADMIN):
        page = _signed_in(browser, who)
        assert page.post(f"/api/drafts/{draft_id}/approve", json={}, headers=CSRF).status_code == 403, who
    with SessionLocal() as db:
        assert db.get(Draft, draft_id).status == "draft_ready"


def test_a_nurse_and_a_junior_cannot_reject_drafts_or_manage_tasks(browser):
    draft_id = _draft("F2")
    nurse = _signed_in(browser, NURSE)
    assert nurse.post(f"/api/drafts/{draft_id}/reject", json={"reason": "Not the right patient at all"}, headers=CSRF).status_code == 403
    assert nurse.post("/api/tasks", json={"title": "Anything"}, headers=CSRF).status_code == 403  # manage_task: Senior
    junior = _signed_in(browser, JUNIOR)
    assert junior.post("/api/tasks", json={"title": "Anything"}, headers=CSRF).status_code == 403


# Role-specific clinical actions. An allowed role passes the role check and then meets the deliberately invalid
# input (an unknown order: 404; an unknown category: 422), so nothing is written; every other role is refused first.
READING = {"category": "no_such_category", "label": "Heart rate", "value": 80, "recorded_at": "2026-10-20T09:00:00"}
ROLE_ACTIONS = [
    ("give_medicine", "/api/medications/orders/evt_no_such_order/administrations", {"status": "given"}, {NURSE: 404}),
    ("record_reading", "/api/icu/readings", READING, {JUNIOR: 422, NURSE: 422}),
    ("order_medicine", "/api/medications/orders", {}, {SENIOR: 422}),
]


@pytest.mark.parametrize("action, path, body, allowed", ROLE_ACTIONS, ids=[a[0] for a in ROLE_ACTIONS])
def test_role_specific_clinical_actions_refuse_every_other_role(browser, action, path, body, allowed):
    for who in EVERYONE:
        status = _signed_in(browser, who).post(path, json=body, headers=CSRF).status_code
        assert status == allowed.get(who, 403), (action, who, status)


def test_billing_drafts_are_hidden_from_clinical_roles_and_open_for_the_admin(browser):
    claim = _draft("F12")
    clinical_note = _draft("F2")
    for who in CLINICAL:
        page = _signed_in(browser, who)
        assert page.get(f"/api/drafts/{claim}").status_code == 404, who
        listed = {d["id"] for d in page.get("/api/drafts?limit=100").json()["drafts"]}
        assert claim not in listed and clinical_note in listed, who
        assert page.get("/api/drafts?feature=F12").json()["drafts"] == [], who
    admin = _signed_in(browser, ADMIN)
    assert admin.get(f"/api/drafts/{claim}").status_code == 200
    assert claim in {d["id"] for d in admin.get("/api/drafts?feature=F12").json()["drafts"]}


def test_the_credit_ledger_is_the_admins_and_the_balance_is_everyones(browser):
    for who in CLINICAL:
        body = _signed_in(browser, who).get("/api/credits").json()
        assert "ledger" not in body and {"balance", "pack_size"} <= set(body), who
    assert "ledger" in _signed_in(browser, ADMIN).get("/api/credits").json()


def test_each_role_reaches_its_own_apis(browser):
    expected = {  # path -> who gets 200; everyone else 403
        "/api/hospital/dashboard": {ADMIN, SENIOR},
        "/api/my-work": {SENIOR, JUNIOR, NURSE},
        "/api/insights/overview": {ADMIN},
    }
    for who in EVERYONE:
        page = _signed_in(browser, who)
        assert page.get("/api/auth/me").json()["user"]["id"] == who
        for path, allowed in expected.items():
            assert page.get(path).status_code == (200 if who in allowed else 403), (who, path)


def test_no_request_value_changes_who_is_acting(browser):
    nurse = _signed_in(browser, NURSE)
    # A header naming the Admin, a body naming the Admin, a role in the query: still the nurse, still refused.
    assert nurse.get("/api/audit", headers={"X-User-Id": ADMIN}).status_code == 403
    assert nurse.get("/api/audit?user_id=u_meera&role=doctor").status_code == 403
    assert nurse.get("/api/auth/me?role=doctor", headers={"X-User-Id": ADMIN}).json()["user"]["id"] == NURSE
    draft_id = _draft("F2")
    refused = nurse.post(f"/api/drafts/{draft_id}/approve", json={"approved_by": "Dr. Arjun Rao", "actor": "Dr. Arjun Rao"},
                         headers={**CSRF, "X-User-Id": SENIOR})
    assert refused.status_code == 403
    # The one-click demo sign-in takes only one of four fixed keys and is off outside local development.
    assert nurse.post("/api/auth/demo", json={"role": "doctor"}, headers=CSRF).status_code == 422


FORGED = "Mallory Forged-Name"


def test_names_sent_in_a_request_body_are_ignored_on_every_draft_and_consent_write(client):
    """The acting person always comes from the session: an editor, actor or approved_by in the body is never stored."""
    from app.models import AuditEntry, TimelineEvent

    from .helpers import ASTHMA, generate_note

    draft = generate_note(client, "F1", ASTHMA)
    assert client.patch(f"/api/drafts/{draft['id']}", json={"content": draft["content"], "editor": FORGED}).status_code == 200
    consent = client.post("/api/patients/pat_ravi/consents", json={"consent_type": "consultation_capture", "granted": True,
                                                                   "actor": FORGED, "note": "Agreed."})
    assert consent.status_code == 200, consent.text
    rejected = client.post(f"/api/drafts/{draft['id']}/reject", json={"reason": "Wrong history for this visit", "actor": FORGED,
                                                                      "approved_by": FORGED})
    assert rejected.status_code == 200, rejected.text
    with SessionLocal() as db:
        assert db.get(Draft, draft["id"]).edited_by == "Dr. Arjun Rao"
        stored = [*db.query(AuditEntry.actor_name, AuditEntry.meta), *db.query(TimelineEvent.author_name,
                                                                              TimelineEvent.approved_by,
                                                                              TimelineEvent.payload)]
    assert FORGED not in repr(stored)


def test_the_frontend_sends_no_actor_name_in_a_request_body():
    """Authorization Phase 1 (assessment AZ-20): the browser never names who is acting; the server ignores it anyway."""
    import re

    sent = re.compile(r"\b(editor|actor|approved_by)\s*:\s*(meta|me|session|user)\b")
    offenders = [f"{path.relative_to(SRC)}:{number}" for path in SRC.rglob("*.ts*")
                 for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if sent.search(line)]
    assert offenders == []


def test_signed_out_and_after_sign_out_every_protected_api_is_401(browser):
    anonymous = browser()
    for path in ("/api/auth/me", "/api/patients", "/api/audit", "/api/recent-patients", "/api/drafts", "/api/credits"):
        assert anonymous.get(path).status_code == 401, path
    assert anonymous.post("/api/credits/packs", json={"size": 1000}, headers=CSRF).status_code == 401
    admin = _signed_in(browser, ADMIN)
    assert admin.get("/api/audit").status_code == 200
    assert admin.post("/api/auth/logout", headers=CSRF).status_code == 200
    assert admin.get("/api/audit").status_code == 401
    assert admin.get("/api/auth/me").status_code == 401


def test_a_forged_session_cookie_is_refused(browser):
    page = browser()
    page.cookies.set("mb_session", "eyJ1c2VyX2lkIjogInVfbWVlcmEifQ==.forged.signature")
    assert page.get("/api/audit").status_code == 401


# ---------------------------------------------------------------- the browser's page guard (components/Shell.tsx)
SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


def test_the_page_guard_fails_closed_on_an_unknown_tab_and_reads_the_role_from_the_server():
    shell = (SRC / "components" / "Shell.tsx").read_text(encoding="utf-8")
    # A known page with an unknown ?tab= renders the 404 page instead of any of the page's content.
    assert 'const unknownTab = !active && ALL_ITEMS.some((item) => item.to.split("?")[0] === location.pathname);' in shell
    assert "if (unknownTab) return <NotFoundPage />;" in shell
    # A real page or tab the role may not open keeps the "Not available" panel; it is not treated as a 404.
    assert "const allowed = !active || canSee(role, active.id);" in shell
    assert "{!allowed ? <NotForRole role={role} page={active!.label} />" in shell
    # Then, on a patient page with no patient open (clinical mode, AZ-12), "No patient selected"; else the page.
    assert ": noPatient ? <NoPatientSelected " in shell and ": <Outlet />}" in shell


def test_an_unknown_url_shows_the_404_page_only_after_sign_in_and_outside_the_shell():
    app = (SRC / "App.tsx").read_text(encoding="utf-8")
    # Signed out, App returns the sign-in page before any route is matched, so no URL reaches the 404 page.
    assert app.index("<SignIn") < app.index("<Routes>")
    # The catch-all sits after the shell's layout route closes, so it renders no sidebar and no page content.
    assert app.index('<Route path="*" element={<NotFoundPage />} />') > app.rindex("</Route>")
    page = (SRC / "pages" / "NotFound.tsx").read_text(encoding="utf-8")
    # "Back to Dashboard" uses the role from the server's session, never the URL or stored state.
    assert "const role = currentRole();" in page
    assert "const home = role ? ROLES[role].home : \"/\";" in page
    assert "Oops! Page Not Found" in page
    roles = (SRC / "components" / "roles.ts").read_text(encoding="utf-8")
    # Outside the offline preview the role is the one the server's session reported, never stored browser state.
    assert "return appRoleFor(session.signedIn()?.role);" in roles
