"""Authorization roadmap Phase 1: every API route has a declared authorization, so a new route without one fails here.

Each route is either guarded by ``require(action)`` (read from its dependencies, router-level ones included) or listed
below with the reason it has none. A route that is neither fails; so does a listed route that no longer exists or has
gained a ``require``, so the list cannot go stale. The patient gate and the 401 for a request with nobody signed in are
checked for every route too.
"""

from __future__ import annotations

import re

import pytest

from app.main import PUBLIC_API_PATHS, app
from app.routes import HOSPITAL_LEVEL_MODULES, MODULE_ROUTERS
from app.services import identity

# Signed out, before sign-in: the middleware's PUBLIC_API_PATHS (CSRF header still required on writes).
PUBLIC = "public: sign-in, sign-out or reset with a code; no one is signed in yet"
# Signed in, acting only on one's own account: password, MFA, passkeys, notices, sessions.
OWN_ACCOUNT = "own account: any signed-in person, on their own account only"
# Signed in; the handler or service decides (and refuses through policy.refuse).
DRAFT_STEP = "in handler: may_act_on_draft step rule by draft type"
BREAK_GLASS = "in handler: CARE_TEAM_ROLES, and refused while CARE_TEAM_MODE is off"
OWN_LIST = "in handler: the signed-in person's own Recent patients list"
# Signed in, every role: reads of the open patient (patient gate) or of hospital-level lists. Phase 2 reviews these.
READ = "read: every signed-in role"
HOSPITAL_READ = "hospital-level read: every signed-in role"

NO_REQUIRE = {
    ("POST", "/api/auth/login"): PUBLIC,
    ("POST", "/api/auth/login/mfa"): PUBLIC,
    ("POST", "/api/auth/login/passkey/options"): PUBLIC,
    ("POST", "/api/auth/login/passkey"): PUBLIC,
    ("POST", "/api/auth/logout"): PUBLIC,
    ("GET", "/api/auth/demo"): PUBLIC,
    ("POST", "/api/auth/demo"): PUBLIC,
    ("POST", "/api/auth/reset"): PUBLIC,
    ("GET", "/api/auth/me"): OWN_ACCOUNT,
    ("POST", "/api/auth/reauth"): OWN_ACCOUNT,
    ("POST", "/api/auth/password"): OWN_ACCOUNT,
    ("GET", "/api/auth/mfa"): OWN_ACCOUNT,
    ("POST", "/api/auth/mfa/setup"): OWN_ACCOUNT,
    ("POST", "/api/auth/mfa/confirm"): OWN_ACCOUNT,
    ("POST", "/api/auth/mfa/backup-codes"): OWN_ACCOUNT,
    ("GET", "/api/auth/passkeys"): OWN_ACCOUNT,
    ("POST", "/api/auth/passkeys/options"): OWN_ACCOUNT,
    ("POST", "/api/auth/passkeys"): OWN_ACCOUNT,
    ("POST", "/api/auth/passkeys/confirm-options"): OWN_ACCOUNT,
    ("POST", "/api/auth/passkeys/remove"): OWN_ACCOUNT,
    ("GET", "/api/auth/notices"): OWN_ACCOUNT,
    ("POST", "/api/auth/notices/dismiss"): OWN_ACCOUNT,
    ("GET", "/api/auth/sessions"): OWN_ACCOUNT,
    ("POST", "/api/auth/sessions/end-others"): OWN_ACCOUNT,
    ("POST", "/api/auth/sessions/end"): OWN_ACCOUNT,
    ("PATCH", "/api/drafts/{draft_id}"): DRAFT_STEP,
    ("POST", "/api/drafts/{draft_id}/approve"): DRAFT_STEP,
    ("POST", "/api/drafts/{draft_id}/revise"): DRAFT_STEP,
    ("POST", "/api/drafts/{draft_id}/reject"): DRAFT_STEP,
    ("POST", "/api/care-team/break-glass/{patient_id}"): BREAK_GLASS,
    ("POST", "/api/recent-patients/{patient_id}"): OWN_LIST,
    ("GET", "/api/recent-patients"): OWN_LIST,
    ("GET", "/api/alerts"): READ,
    ("GET", "/api/discharge/readiness"): READ,
    ("GET", "/api/discharge/{draft_id}/print"): READ,
    ("GET", "/api/discharge/reports"): READ,
    ("GET", "/api/document-requests"): READ,
    ("GET", "/api/documents"): READ,
    ("GET", "/api/documents/{document_id}"): READ,
    ("GET", "/api/documents/{document_id}/image"): READ,
    ("GET", "/api/documents/{document_id}/file"): READ,
    ("GET", "/api/drafts"): READ,
    ("GET", "/api/drafts/{draft_id}"): READ,
    ("GET", "/api/icu/flow-sheet"): READ,
    ("GET", "/api/investigation-requests"): READ,
    ("GET", "/api/investigations"): READ,
    ("GET", "/api/medications"): READ,
    ("GET", "/api/medications/reconciliation"): READ,
    ("GET", "/api/medications/administrations"): READ,
    ("GET", "/api/meta"): READ,
    ("GET", "/api/modules"): READ,
    ("GET", "/api/patients/{patient_id}"): READ,
    ("GET", "/api/patients/{patient_id}/state"): READ,
    ("GET", "/api/patients/{patient_id}/consents"): READ,
    ("GET", "/api/patients/{patient_id}/timeline"): READ,
    ("GET", "/api/patients/{patient_id}/progress"): READ,
    ("GET", "/api/events/{event_id}"): READ,
    ("GET", "/api/notes/latest"): READ,
    ("GET", "/api/progress-notes"): READ,
    ("GET", "/api/referrals"): READ,
    ("GET", "/api/tasks"): READ,
    ("GET", "/api/hospital/patients"): HOSPITAL_READ,
    ("GET", "/api/demo/status"): HOSPITAL_READ,
    ("GET", "/api/patients"): HOSPITAL_READ,
    ("GET", "/api/credits"): HOSPITAL_READ,
}

# Actions no route names in require(): they are checked in services, through policy.decide (can).
SERVICE_ENFORCED = {"edit_draft", "approve_draft", "reject_draft", "sign_discharge", "acknowledge_critical_alert"}


def _effective_routes():
    """Every API route as served, with its router-level dependencies. Newer FastAPI keeps included routes behind
    the included router, not in app.routes; the count check below fails loudly if that API changes."""
    included = [r for r in app.routes if type(r).__name__ == "_IncludedRouter"]
    return [route for router in included for route in router.effective_route_contexts()]


def _dependencies(dependant, out=None) -> list:
    out = [] if out is None else out
    for dependency in dependant.dependencies:
        out.append(dependency.call)
        _dependencies(dependency, out)
    return out


ROUTES = [(method, route.path, route) for route in _effective_routes() for method in sorted(route.methods)]


def _actions(route) -> set[str]:
    return {call.action for call in _dependencies(route.dependant) if hasattr(call, "action")}


def test_every_route_is_listed():
    written = sum(len([r for r in router.routes if hasattr(r, "methods")]) for router in MODULE_ROUTERS)
    assert len(_effective_routes()) == written > 100


def test_every_route_has_a_declared_authorization():
    missing = [f"{method} {path}" for method, path, route in ROUTES if not _actions(route)
               and (method, path) not in NO_REQUIRE]
    assert missing == [], "add require(action) to these routes, or list them in NO_REQUIRE with the reason"


def test_the_list_of_routes_without_require_is_current():
    served = {(method, path): route for method, path, route in ROUTES}
    gone = [key for key in NO_REQUIRE if key not in served]
    guarded = [key for key in NO_REQUIRE if key in served and _actions(served[key])]
    assert gone == [] and guarded == []


def test_every_action_is_enforced_somewhere_and_named_in_the_permission_table():
    on_routes = set().union(*(_actions(route) for _, _, route in ROUTES))
    assert on_routes <= set(identity.PERMISSIONS)
    assert on_routes | SERVICE_ENFORCED == set(identity.PERMISSIONS)
    assert not on_routes & SERVICE_ENFORCED


def test_public_routes_are_exactly_the_middlewares_sign_in_exceptions():
    public = {path for (_, path), reason in NO_REQUIRE.items() if reason == PUBLIC}
    assert public == PUBLIC_API_PATHS - {"/api/health"}


# Hospital-level modules whose route still shows one patient's record: gated, so the patient is checked and read-trailed.
PATIENT_READS_IN_HOSPITAL_MODULES = {("GET", "/api/dashboard"), ("GET", "/api/demo/status")}


def test_every_clinical_route_has_the_patient_gate():
    for method, path, route in ROUTES:
        module = route.endpoint.__module__.rsplit(".", 1)[-1]
        gated = identity.require_browsable_patient in _dependencies(route.dependant)
        expected = module not in HOSPITAL_LEVEL_MODULES or (method, path) in PATIENT_READS_IN_HOSPITAL_MODULES
        assert gated is expected, f"{method} {path}"
        if "{patient_id}" in path:
            assert gated, f"{method} {path} names a patient but is not gated"


@pytest.mark.parametrize("method, path", [(m, p) for m, p, _ in ROUTES if p not in PUBLIC_API_PATHS])
def test_nobody_signed_in_is_refused_on_every_other_route(_client, method, path):
    # The shared client without a demo reset: the middleware refuses before any handler, so nothing is written.
    url = re.sub(r"\{[^}]+\}", "x_missing", path)
    response = _client.request(method, url, headers={"X-User-Id": ""})
    assert response.status_code == 401, f"{method} {path}: {response.status_code}"
