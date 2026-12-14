"""Who is acting, which patient they are open on, and what that actor may do.

The demo has no passwords. The browser sends ``X-User-Id`` and ``X-Patient-Id``; a middleware
stores them in a per-request context so routes and services can read them without a request
object. Staff roles are Admin (Dr. Meera Shah, role id ``doctor``: registration, billing, audit and
the dashboard, with read-only patient pages), Senior doctor, Junior doctor and Nurse, who do the
clinical work (see ``PERMISSIONS``). The patient is Ravi.

``ingest`` belongs to a system actor (the hospital system link). It is not selectable and is
not a person: it is chosen by the ``X-System-Id`` header on the ingest routes only.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass

from fastapi import HTTPException, Request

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
    User("u_arjun", "Dr. Arjun Rao", "senior_doctor", "/tasks"),
    User("u_kiran", "Dr. Kiran Patel", "junior_doctor", "/tasks"),
    User("u_anita", "Nurse Anita Rao", "nurse", "/tasks"),
]
ROLE_LABELS = {"doctor": "Admin", "senior_doctor": "Senior doctor", "junior_doctor": "Junior doctor", "nurse": "Nurse"}
TASK_ROLES = ("senior_doctor", "junior_doctor", "nurse")
STARTER_USERS = tuple(USERS)  # the seed list; USERS itself is replaced from the users table in clinical mode
DIRECTORY = {user.id: user for user in USERS}
TASK_ASSIGNEES = {user.role: user for user in USERS if user.role in TASK_ROLES}
DEFAULT_USER_ID = "u_meera"
DEFAULT_PATIENT_ID = "pat_ravi"


# System actors are not people and cannot be named in X-User-Id.
SYSTEM_ROLE = "integration"
SYSTEM_ACTOR_HEADER = "x-system-id"
SYSTEM_ACTORS = {
    "sys_hms": User("sys_hms", "Hospital system link", SYSTEM_ROLE, "/dashboard"),
}


def _home_for(role: str) -> str:
    return "/dashboard" if role in ("doctor", SYSTEM_ROLE) else "/tasks"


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
        rows = list(db.scalars(select(StaffUser).where(StaffUser.is_active.is_(True))))
    # A fixed order, not the table's: the starter staff in their usual order, then the rest by name.
    # It is the order /api/users shows, and it decides which of two same-role staff gets that role's tasks.
    starter = {user.id: index for index, user in enumerate(STARTER_USERS)}
    rows.sort(key=lambda row: (starter.get(row.id, len(starter)), row.display_name, row.id))
    loaded = [
        User(row.id, row.display_name, row.role, _home_for(row.role))
        for row in rows
        if row.is_person
    ]
    USERS[:] = loaded
    DIRECTORY.clear()
    DIRECTORY.update({user.id: user for user in loaded})
    TASK_ASSIGNEES.clear()
    TASK_ASSIGNEES.update({user.role: user for user in loaded if user.role in TASK_ROLES})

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
    "view_dashboard": {ADMIN, SENIOR},
    "view_insights": {ADMIN},  # the Admin tabs: hospital activity, staff workload, MediBytes performance, credits
    "progress_report": {ADMIN, *CLINICAL},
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
    "order_medicine": {SENIOR},  # Junior is provisional: add JUNIOR here once the clinical lead confirms
    "give_medicine": {NURSE},
    "reconcile": DOCTORS,
    "resolve_discrepancy": DOCTORS,
    "review_lab": DOCTORS,
    "record_reading": {JUNIOR, NURSE},
    "upload_document": {ADMIN, *CLINICAL},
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

_user_id: ContextVar[str] = ContextVar("acting_user_id", default=DEFAULT_USER_ID)
_patient_id: ContextVar[str] = ContextVar("acting_patient_id", default=DEFAULT_PATIENT_ID)


def set_context(user_id: str | None, patient_id: str | None) -> tuple[Token, Token]:
    """Set the per-request actor and patient.

    Permissive about the patient on purpose: the cohort seed and the hospital dashboard pin
    cohort ids through here. Clinical routes refuse non-browsable patients through
    ``require_browsable_patient``.
    """
    if user_id and user_id not in DIRECTORY:
        raise ValueError(f"Unknown user {user_id}")
    return _user_id.set(user_id or DEFAULT_USER_ID), _patient_id.set(patient_id or DEFAULT_PATIENT_ID)


def reset_context(tokens: tuple[Token, Token]) -> None:
    _user_id.reset(tokens[0])
    _patient_id.reset(tokens[1])


def acting_user() -> User:
    return DIRECTORY[_user_id.get()]


def acting_name() -> str:
    return acting_user().name


def current_patient_id() -> str:
    return _patient_id.get()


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
    for patient_id in (current_patient_id(), request.path_params.get("patient_id")):
        if patient_id is not None and not is_browsable(patient_id):
            raise HTTPException(403, f"Patient {patient_id} is not available in this view")


def can(action: str, user: User | None = None) -> bool:
    return (user or acting_user()).role in PERMISSIONS[action]


def require(action: str):
    """Route dependency: 403 unless the actor may do ``action``.

    One decorator for every route, so a later role can be added without touching routes.
    Actions held by the system role are checked against ``X-System-Id`` instead of the user.
    """
    if action not in PERMISSIONS:
        raise KeyError(f"Unknown action {action}")
    system_only = PERMISSIONS[action] == {SYSTEM_ROLE}

    def check(request: Request) -> User:
        if system_only:
            actor = SYSTEM_ACTORS.get(request.headers.get(SYSTEM_ACTOR_HEADER) or "")
            if not actor:
                raise HTTPException(403, f"Only the hospital system link may {action.replace('_', ' ')}")
            return actor
        user = acting_user()
        if user.role not in PERMISSIONS[action]:
            raise HTTPException(403, f"{user.name} ({user.role}) may not {action.replace('_', ' ')}")
        return user

    return check
