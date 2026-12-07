"""Who is acting, which patient they are open on, and what that actor may do.

The demo has no passwords. The browser sends ``X-User-Id`` and ``X-Patient-Id``; a middleware
stores them in a per-request context so routes and services can read them without a request
object. Staff roles are Admin (Dr. Meera Shah, role id ``doctor``, holds every action), Senior
doctor, Junior doctor and Nurse; the last three work the tasks given to their role. The patient
is Ravi.

``ingest`` belongs to a system actor (the hospital system link). It is not selectable and is
not a person: it is named by the ``X-System-Id`` header on the integration routes only, and must
prove itself with the secret key in ``X-System-Key`` (checked against a configured SHA-256 hash).
"""

from __future__ import annotations

import hashlib
import hmac
import re
from contextvars import ContextVar, Token
from dataclasses import dataclass

from fastapi import HTTPException, Request

from .. import config


@dataclass(frozen=True)
class User:
    id: str
    name: str
    role: str
    home: str  # page this user lands on


USERS = [
    # Admin ("doctor" role id, kept for compatibility): holds every action and hands out tasks.
    User("u_meera", "Dr. Meera Shah", "doctor", "/timeline"),
    # Staff who receive tasks. They see and work only the tasks given to their role.
    User("u_arjun", "Dr. Arjun Rao", "senior_doctor", "/tasks"),
    User("u_kiran", "Dr. Kiran Patel", "junior_doctor", "/tasks"),
    User("u_anita", "Nurse Anita Rao", "nurse", "/tasks"),
]
ROLE_LABELS = {"doctor": "Admin", "senior_doctor": "Senior doctor", "junior_doctor": "Junior doctor", "nurse": "Nurse"}
TASK_ROLES = ("senior_doctor", "junior_doctor", "nurse")
DIRECTORY = {user.id: user for user in USERS}
TASK_ASSIGNEES = {user.role: user for user in USERS if user.role in TASK_ROLES}
DEFAULT_USER_ID = "u_meera"
DEFAULT_PATIENT_ID = "pat_ravi"


# System actors are not people and cannot be named in X-User-Id.
SYSTEM_ROLE = "integration"
SYSTEM_ACTOR_HEADER = "x-system-id"
SYSTEM_KEY_HEADER = "x-system-key"
SYSTEM_ACTORS = {
    "sys_hms": User("sys_hms", "Hospital system link", SYSTEM_ROLE, "/dashboard"),
}
HOSPITAL_LINK = SYSTEM_ACTORS["sys_hms"]
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")

# action -> roles allowed. Every action is the doctor's, except ingest, which is the system's.
PERMISSIONS: dict[str, set[str]] = {
    "consent": {"doctor"},
    "edit_draft": {"doctor"},
    "approve_draft": {"doctor"},
    "reject_draft": {"doctor"},
    "verify_allergy": {"doctor"},
    "accept_tasks": {"doctor"},
    "clinical_draft": {"doctor"},
    "transcribe_voice": {"doctor", "senior_doctor", "junior_doctor", "nurse"},
    "discharge_draft": {"doctor"},
    "review_lab": {"doctor"},
    "run_rules": {"doctor"},
    "acknowledge_alert": {"doctor"},
    "dismiss_alert": {"doctor"},
    "reconcile": {"doctor"},
    "manage_task": {"doctor"},
    "work_task": {"doctor", "senior_doctor", "junior_doctor", "nurse"},
    "upload_document": {"doctor"},
    "confirm_document": {"doctor"},
    "send_request": {"doctor"},
    "records_request": {"doctor"},
    "revenue_work": {"doctor"},
    "order_medicine": {"doctor"},
    "give_medicine": {"doctor"},
    "resolve_discrepancy": {"doctor"},
    "record_reading": {"doctor"},
    "ingest": {SYSTEM_ROLE},
    "buy_credits": {"doctor"},
    "register_patient": {"doctor"},
    # Dictate, edit and approve a referral (part one of the hospital referral form).
    "refer": {"doctor", "senior_doctor"},
    # Generate the discharge summary report from the record (everyone may view it).
    "discharge_report": {"doctor", "senior_doctor", "junior_doctor"},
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


def authenticate_system(request: Request, action: str) -> User:
    """The system actor named by ``X-System-Id``, proven by the key in ``X-System-Key``.

    Fails closed: with no valid key hash configured every request is refused (403), and there is
    no demo bypass. An unknown system id is 403; a missing or wrong key is 401. ``X-User-Id`` is
    never consulted, so a person's header can neither help nor hinder a system request.
    """
    expected = config.settings.integration_key_sha256
    if not _SHA256_HEX.fullmatch(expected or ""):
        raise HTTPException(403, "The hospital system link is not configured")
    actor = SYSTEM_ACTORS.get(request.headers.get(SYSTEM_ACTOR_HEADER) or "")
    if not actor:
        raise HTTPException(403, f"Only the hospital system link may {action.replace('_', ' ')}")
    key = request.headers.get(SYSTEM_KEY_HEADER) or ""
    presented = hashlib.sha256(key.encode("utf-8")).hexdigest()
    if not key or not hmac.compare_digest(presented, expected):
        raise HTTPException(401, "The hospital system link key is missing or not valid")
    return actor


def require(action: str):
    """Route dependency: 403 unless the actor may do ``action``.

    One decorator for every route, so a later role can be added without touching routes.
    Actions held by the system role are checked by ``authenticate_system`` instead of the user.
    """
    if action not in PERMISSIONS:
        raise KeyError(f"Unknown action {action}")
    system_only = PERMISSIONS[action] == {SYSTEM_ROLE}

    def check(request: Request) -> User:
        if system_only:
            return authenticate_system(request, action)
        user = acting_user()
        if user.role not in PERMISSIONS[action]:
            raise HTTPException(403, f"{user.name} ({user.role}) may not {action.replace('_', ' ')}")
        return user

    return check
