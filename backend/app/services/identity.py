"""Who is acting, which patient they are open on, and what that actor may do.

Staff sign in with a password (``services/auth.py``); the acting user comes from the signed
session cookie, never from a header the browser can set. Only the test harness
(``MEDIBYTES_ENV=test``) may name the actor with ``X-User-Id``. The open patient comes from
``X-Patient-Id``. A middleware stores both in a per-request context so routes and services can read
them without a request object. There is no default actor: an API request with no signed-in user is
refused (401), and code that runs outside a request must set its actor explicitly. Staff roles are Admin (Dr. Meera Shah, role id ``doctor``: registration, billing, audit and
the dashboard, with read-only patient pages), Senior doctor, Junior doctor and Nurse, who do the
clinical work (see ``PERMISSIONS``). The patient is Ravi.

``ingest`` belongs to a system actor (the hospital system link). It is not selectable and is
not a person: it is chosen by ``X-System-Id`` on the system-only routes, with ``X-System-Secret``.
"""

from __future__ import annotations

import hmac
import secrets
import threading
from contextvars import ContextVar, Token
from dataclasses import dataclass

from fastapi import HTTPException, Request

from ..errors import UserFacingError
from ..config import settings


@dataclass(frozen=True)
class User:
    id: str
    name: str
    role: str
    home: str  # page this user lands on


USERS = [
    # Admin ("doctor" role id, kept for compatibility): registration, billing, audit, dashboard; no clinical sign-off.
    User("u_meera", "Dr. Meera Shah", "doctor", "/dashboard"),
    # Staff who receive tasks. They see and work only the tasks given to their role.
    User("u_arjun", "Dr. Arjun Rao", "senior_doctor", "/dashboard"),
    User("u_kiran", "Dr. Kiran Patel", "junior_doctor", "/dashboard"),
    User("u_anita", "Nurse Anita Rao", "nurse", "/dashboard"),
]
ROLE_LABELS = {"doctor": "Admin", "senior_doctor": "Senior doctor", "junior_doctor": "Junior doctor", "nurse": "Nurse"}
TASK_ROLES = ("senior_doctor", "junior_doctor", "nurse")
STARTER_USERS = tuple(USERS)  # the seed list; USERS itself is replaced from the users table in clinical mode
DIRECTORY = {user.id: user for user in USERS}
TASK_ASSIGNEES = {user.role: user for user in USERS if user.role in TASK_ROLES}
# The open patient when none is named: the demo patient, kept for demo use (lead decision, Phase 1).
# It is not an identity; who is acting always has to be named.
DEFAULT_PATIENT_ID = "pat_ravi"


# System actors are not people and cannot be named in X-User-Id.
SYSTEM_ROLE = "integration"
SYSTEM_ACTOR_HEADER = "x-system-id"
SYSTEM_ACTORS = {
    "sys_hms": User("sys_hms", "Hospital system link", SYSTEM_ROLE, "/dashboard"),
}


def _home_for(role: str) -> str:
    return "/dashboard"  # every role starts on its own dashboard (the Admin's, the Senior's, My Work, My Shift)


def seed_database_users() -> None:
    """Seed the approved starter directory once; PostgreSQL becomes the runtime source."""
    if not settings.clinical_pg_schema:
        return
    from ..db import SessionLocal
    from ..models import StaffUser

    # The starter list, not the in-process directory: load_database_users replaces USERS with the table.
    rows = [*STARTER_USERS, *SYSTEM_ACTORS.values()]
    with SessionLocal() as db:
        for person in rows:
            # Insert only: an existing row is the admin's (deactivated, renamed or re-roled) and is kept.
            if db.get(StaffUser, person.id) is None:
                db.add(StaffUser(
                    tenant_id=settings.tenant_id,
                    id=person.id,
                    display_name=person.name,
                    role=person.role,
                    is_person=person.role != SYSTEM_ROLE,
                    is_active=True,
                ))
        db.commit()


def load_database_users() -> None:
    """Refresh the in-process directory from the tenant's users table."""
    if not settings.clinical_pg_schema:
        return
    from sqlalchemy import select

    from ..db import SessionLocal
    from ..models import StaffUser

    with SessionLocal() as db:
        # This hospital only, by an explicit filter: a login that bypasses row-level security (a superuser) must not
        # load another hospital's staff, who could then be found, recovered or recreated here (AZ-02 review).
        rows = list(db.scalars(select(StaffUser).where(StaffUser.is_active.is_(True),
                                                       StaffUser.tenant_id == settings.tenant_id)))
    # A fixed order, not the table's: the starter staff in their usual order, then the rest by name.
    # It is the order /api/users shows, and it decides which of two same-role staff gets that role's tasks.
    starter = {user.id: index for index, user in enumerate(STARTER_USERS)}
    rows.sort(key=lambda row: (starter.get(row.id, len(starter)), row.display_name, row.id))
    loaded = [
        User(row.id, row.display_name, row.role, _home_for(row.role))
        for row in rows
        if row.is_person
    ]
    with _RELOAD:
        _replace_in_place(DIRECTORY, {user.id: user for user in loaded})
        _replace_in_place(TASK_ASSIGNEES, {user.role: user for user in loaded if user.role in TASK_ROLES})
        USERS[:] = loaded  # one slice assignment: never seen empty


# Other modules import DIRECTORY, USERS and TASK_ASSIGNEES by name, so a reload changes those objects in place;
# replacing them would leave the importers with a stale copy. One reload at a time; readers never wait.
_RELOAD = threading.Lock()


def _replace_in_place(current: dict, wanted: dict) -> None:
    """Make ``current`` equal ``wanted`` without an empty moment: add and replace first, then drop the rest, so a
    lookup of anyone in both never misses (authorization AZ-17)."""
    current.update(wanted)
    for key in [key for key in list(current) if key not in wanted]:
        current.pop(key, None)


def refresh_if_changed(row) -> None:
    """Clinical mode: reload this worker's copy of the directory when a person's users row disagrees with it: an
    active person missing from it (added or reactivated since start-up), or whose role or name changed, or a
    deactivated person still in it. Other workers follow at their next request that involves the person. Other
    modes use the list in code."""
    if not settings.clinical_pg_schema or not row.is_person:
        return
    known = DIRECTORY.get(row.id)
    if row.is_active:
        stale = known is None or known.role != row.role or known.name != row.display_name
    else:
        stale = known is not None
    if stale:
        load_database_users()

# action -> roles allowed. Admin (role id "doctor") runs the hospital: registration, billing, audit and
# the dashboard. Clinical work belongs to the clinical roles; Admin keeps read-only patient pages.
ADMIN, SENIOR, JUNIOR, NURSE = "doctor", "senior_doctor", "junior_doctor", "nurse"
DOCTORS = {SENIOR, JUNIOR}
CLINICAL = {SENIOR, JUNIOR, NURSE}
PERMISSIONS: dict[str, set[str]] = {
    "register_patient": {ADMIN},
    "revenue_work": {ADMIN},  # also edits, approves and rejects the F12/F13 billing drafts
    "buy_credits": {ADMIN},
    "view_audit": {ADMIN},
    "reset_workspace": {ADMIN},
    "manage_accounts": {ADMIN},  # issue a password reset code, reset someone's authenticator (never one's own)
    "review_care_team": {ADMIN},  # who opened which patient outside a care team (was an inline Admin check)
    "view_dashboard": {ADMIN, SENIOR},
    "view_insights": {ADMIN},  # the Admin tabs: hospital activity, staff workload, MediBytes performance, credits
    "progress_report": CLINICAL,  # Admin removed (D-AZ-12): the report is an approved entry in the patient record
    "consent": DOCTORS,
    "clinical_draft": DOCTORS,
    "edit_draft": DOCTORS,
    "approve_draft": {SENIOR},  # clinical drafts into the record
    "reject_draft": {SENIOR},
    "discharge_draft": DOCTORS,
    "sign_discharge": {SENIOR},
    "discharge_report": DOCTORS,
    "verify_allergy": DOCTORS,
    "acknowledge_alert": CLINICAL,  # critical alerts: also needs acknowledge_critical_alert
    "acknowledge_critical_alert": {SENIOR},
    "dismiss_alert": {SENIOR},
    "run_rules": {SYSTEM_ROLE},  # rules run automatically after approvals and orders; no person's button
    "order_medicine": {SENIOR},  # Junior refused: clinical lead decision D-AZ-12 (2026-12-29)
    "give_medicine": {NURSE},
    "reconcile": DOCTORS,
    "resolve_discrepancy": DOCTORS,
    "review_lab": DOCTORS,
    "record_reading": {JUNIOR, NURSE},
    "upload_document": CLINICAL,  # Admin removed (D-AZ-12); registration uploads use /intake/document (register_patient)
    "confirm_document": DOCTORS,
    "send_request": DOCTORS,
    "records_request": {ADMIN, SENIOR},
    "manage_task": {SENIOR},
    "accept_tasks": {SENIOR},
    "work_task": CLINICAL,
    "transcribe_voice": CLINICAL,
    "refer": {SENIOR},
    "ingest": {SYSTEM_ROLE},
}

# No default actor: unset means nobody is acting, and acting_user() refuses (fail closed).
_user_id: ContextVar[str | None] = ContextVar("acting_user_id", default=None)
# None: the request named no patient. selected_patient_id() applies the demo default (D-AZ-11).
_patient_id: ContextVar[str | None] = ContextVar("acting_patient_id", default=None)

NO_ACTOR = "No one is signed in. Sign in and try again."
NO_PATIENT = "No patient is selected. Open a patient from the Patients list."


def set_context(user_id: str | None, patient_id: str | None) -> tuple[Token, Token]:
    """Set the per-request actor and patient. ``user_id=None`` leaves nobody acting.

    Permissive about the patient on purpose: the cohort seed and the hospital dashboard pin
    cohort ids through here. Clinical routes refuse non-browsable patients through
    ``require_browsable_patient``.
    """
    if user_id is not None and user_id not in DIRECTORY:
        raise UserFacingError(f"Unknown user {user_id}")
    return _user_id.set(user_id), _patient_id.set(patient_id or None)


def set_system_context(system_id: str, patient_id: str | None) -> tuple[Token, Token]:
    """Act as a system actor (the hospital system link), never as a person."""
    if system_id not in SYSTEM_ACTORS:
        raise UserFacingError(f"Unknown system {system_id}")
    return _user_id.set(system_id), _patient_id.set(patient_id or None)


def reset_context(tokens: tuple[Token, Token]) -> None:
    _user_id.reset(tokens[0])
    _patient_id.reset(tokens[1])


def acting_user() -> User:
    user_id = _user_id.get()
    actor = DIRECTORY.get(user_id) or SYSTEM_ACTORS.get(user_id) if user_id else None
    if actor is None:
        raise HTTPException(401, NO_ACTOR)
    return actor


# The request being served: method, path and a random id, for the audit trail (never a query string,
# address, user agent or cookie). Set by main.request_context_middleware.
_request: ContextVar[dict | None] = ContextVar("audit_request", default=None)


def set_request_context(method: str, path: str, scope: dict | None = None) -> Token:
    # The ASGI scope is kept by reference so policy.refuse can read the matched route's template after routing.
    return _request.set({"method": method, "path": path, "request_id": secrets.token_hex(8), "scope": scope or {}})


def request_scope() -> dict:
    """The ASGI scope of the request being served ({} outside a request)."""
    request = _request.get()
    return request["scope"] if request else {}


def reset_request_context(token: Token) -> None:
    _request.reset(token)


def audit_context(actor_id: str | None = None) -> dict:
    """Who and which request, as recorded on a new audit entry. Empty when there is neither."""
    context = {}
    user_id = actor_id or _user_id.get()
    if user_id:
        context["user_id"] = user_id
    request = _request.get()
    if request:
        context.update(request_method=request["method"], request_path=request["path"], request_id=request["request_id"])
    return context


def acting_name() -> str:
    return acting_user().name


def clinical_mode() -> bool:
    """PostgreSQL with the clinical schema: a real hospital's data, where nothing defaults to the demo patient."""
    return settings.clinical_pg_schema and settings.database_url.startswith("postgresql")


def selected_patient_id() -> str | None:
    """The open patient. A request that names none gets the demo patient on SQLite and the demo, and no
    patient in clinical mode (D-AZ-11, clinical lead approved): None, never a silent fallback."""
    return _patient_id.get() or (None if clinical_mode() else DEFAULT_PATIENT_ID)


def current_patient_id() -> str:
    """The open patient, for work that needs one. In clinical mode with none selected: 400 (lazy, AZ-12)."""
    patient_id = selected_patient_id()
    if patient_id is None:
        raise UserFacingError(NO_PATIENT)
    return patient_id


def is_browsable(patient_id: str | None) -> bool:
    """A record opens when the patient is registered (Ravi, or anyone added through POST /patients)."""
    if not patient_id:
        return False
    from ..db import SessionLocal
    from ..models import Patient

    with SessionLocal() as db:
        return db.get(Patient, patient_id) is not None


def require_browsable_patient(request: Request) -> None:
    """Router dependency for clinical routes: 403 for a patient that is not browsable.

    Checks the patient named by ``X-Patient-Id`` and a ``{patient_id}`` path parameter.
    Hospital-level routes are left out of this dependency in ``routes/__init__.py``.
    """
    from . import policy

    for patient_id in (selected_patient_id(), request.path_params.get("patient_id")):  # None: nothing to check
        policy.enforce(policy.decide_patient(patient_id), f"Patient {patient_id} is not available in this view")
    # Only a patient the request names (never the default patient), and not the break-glass and review routes.
    patient_id = request.path_params.get("patient_id") or request.headers.get("x-patient-id")
    if patient_id and not request.url.path.startswith("/api/care-team/"):
        from . import care_team, read_trail

        care_team.observe(patient_id)  # CARE_TEAM_MODE=log only: records, never refuses
        read_trail.record(patient_id, f"{request.method} {policy.route_template() or '(unrouted)'}")  # AZ-06


def system_secret_ok(request: Request) -> bool:
    """X-System-Secret matches SYSTEM_LINK_SECRET. Unset secret: no system access (fail closed)."""
    secret = settings.system_link_secret
    # Bytes, not str: compare_digest raises on a non-ASCII str, and a header can carry any byte.
    sent = request.headers.get("x-system-secret", "").encode("utf-8", "surrogateescape")
    return bool(secret) and hmac.compare_digest(sent, secret.encode())


def can(action: str, user: User | None = None) -> bool:
    """A question, not a refusal: nothing is recorded. Refuse through ``policy.refuse`` or ``require``."""
    from . import policy

    return policy.decide(action, user).allowed


def require(action: str):
    """Route dependency: 403 unless the actor may do ``action``.

    One decorator for every route, so a later role can be added without touching routes.
    Actions held by the system role are checked against ``X-System-Id`` instead of the user.
    """
    if action not in PERMISSIONS:
        raise KeyError(f"Unknown action {action}")
    system_only = PERMISSIONS[action] == {SYSTEM_ROLE}

    def check(request: Request) -> User:
        from . import policy

        if system_only:
            # The secret is checked here too, so a signed-in user sending X-System-Id cannot borrow the link.
            policy.enforce(policy.decide_system_link(action, request),
                           f"Only the hospital system link may {action.replace('_', ' ')}")
            return SYSTEM_ACTORS[request.headers[SYSTEM_ACTOR_HEADER]]
        user = acting_user()
        policy.enforce(policy.decide(action, user), f"{user.name} ({user.role}) may not {action.replace('_', ' ')}")
        return user

    check.system_only = system_only  # the middleware lets X-System-Id act only on these routes
    check.action = action  # read by the route-authorization guard test
    return check
