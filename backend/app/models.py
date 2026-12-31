from sqlalchemy import BigInteger, Boolean, Column, Float, Integer, LargeBinary, String, Text
from sqlalchemy.orm import deferred

from .db import Base, DateTimeType as DateTime, JSONType as JSON, RelativeFilePathType, TextArrayType, register_columns, utcnow


class Patient(Base):
    __tablename__ = "patients"

    id = Column(String, primary_key=True)
    mrn = Column(String, nullable=False)
    name = Column(String, nullable=False)
    age = Column(Integer, nullable=False)
    sex = Column(String, nullable=False)
    allergies = Column(JSON, default=list)
    problems = Column(JSON, default=list)
    weight_kg = Column(Float)
    height_cm = Column(Float)
    code_status = Column(String, default="Full code")
    created_at = Column(DateTime, default=utcnow)


class StaffUser(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True)
    display_name = Column(String, nullable=False)
    role = Column(String, nullable=False)
    is_person = Column(Boolean, nullable=False, default=True)
    email = Column(String)
    password_hash = Column(Text)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=utcnow)


class UserSession(Base):
    """A signed-in browser (services/auth.py). The cookie holds a random id and only its SHA-256 is
    stored, so reading this table signs no one in. Times are real time, never the demo clock."""

    __tablename__ = "user_sessions"

    id_hash = Column(LargeBinary, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    created_at = Column(DateTime, nullable=False)
    last_seen_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)  # absolute: sign-in + SESSION_MAX_AGE_SECONDS, never extended
    revoked_at = Column(DateTime)
    revoked_reason = Column(String)  # logout | password_change | deactivated | mfa_reset | role_change | signed_out_elsewhere | passkey_removed
    reauth_at = Column(DateTime)  # password re-entered in this session: high-risk Admin actions for 5 minutes
    role = Column(String)  # the role granted at sign-in; a different current role ends the session (NULL: before 0015)
    auth_method = Column(String)  # password | password_totp | password_backup_code | password_passkey | local_demo


register_columns("user_sessions", {"reauth_at": "DATETIME", "role": "VARCHAR", "auth_method": "VARCHAR"})


class MfaFactor(Base):
    """A person's authenticator app (services/mfa.py): the seed as AES-256-GCM ciphertext and the last 30-second step
    accepted, so a code is never accepted twice. A reset clears the seed; the row stays (no DELETE in production)."""

    __tablename__ = "mfa_factors"

    user_id = Column(String, primary_key=True)
    secret_enc = Column(LargeBinary)
    key_id = Column(String)
    last_step = Column(BigInteger)
    confirmed_at = Column(DateTime)


class MfaBackupCode(Base):
    """One single-use backup code, as SHA-256. used_at also marks codes replaced by a new set or a reset."""

    __tablename__ = "mfa_backup_codes"

    code_hash = Column(LargeBinary, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    created_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime)


class PasskeyCredential(Base):
    """A passkey registered as a second factor (services/passkeys.py): the credential id and public key only, never a
    private key. Removed passkeys are marked, never deleted; "review" blocks one whose signature counter went back."""

    __tablename__ = "passkey_credentials"

    id = Column(String, primary_key=True)  # random; the handle the person's own list uses
    user_id = Column(String, nullable=False, index=True)
    credential_id = Column(LargeBinary, nullable=False, unique=True)
    public_key = Column(LargeBinary, nullable=False)  # COSE public key
    sign_count = Column(BigInteger, nullable=False, default=0)
    transports = Column(String)  # comma-separated hints from the browser (usb, nfc, hybrid, internal...)
    attachment = Column(String, nullable=False)  # platform | cross-platform, as the browser reported it
    aaguid = Column(String)
    name = Column(String, nullable=False)
    status = Column(String, nullable=False, default="active")  # active | review | removed
    created_at = Column(DateTime, nullable=False)
    last_used_at = Column(DateTime)
    flagged_at = Column(DateTime)
    removed_at = Column(DateTime)
    removed_reason = Column(String)  # user | mfa_reset | policy


class PasskeyChallenge(Base):
    """A WebAuthn challenge: one person, one purpose, five minutes, used once (used_at set before verifying)."""

    __tablename__ = "passkey_challenges"

    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    purpose = Column(String, nullable=False)  # register | sign_in
    challenge = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime)


class PasskeyException(Base):
    """A recorded exception allowing passkeys stored in the person's own computer (not a shared ward PC): both
    approvers by name and the reason. Set only by ``python -m app.passkey_exception``; audited."""

    __tablename__ = "passkey_exceptions"

    user_id = Column(String, primary_key=True)
    allowed = Column(Boolean, nullable=False, default=False)
    it_approver = Column(String)
    department_approver = Column(String)
    reason = Column(Text)
    recorded_at = Column(DateTime, nullable=False)


class PasswordResetCode(Base):
    """A one-time password reset code an Admin handed over in person (services/password_reset.py), as SHA-256."""

    __tablename__ = "password_reset_codes"

    code_hash = Column(LargeBinary, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    issued_by = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime)


class LoginThrottle(Base):
    """Sign-in failures for one user name or trusted browser (services/login_limits.py), shared by every worker.
    key_hash is a keyed hash, never the name as typed. Times are Unix seconds."""

    __tablename__ = "login_throttle"

    kind = Column(String, primary_key=True)  # account | device
    key_hash = Column(LargeBinary, primary_key=True)
    failures = Column(Integer, nullable=False, default=0)
    last_failure = Column(Float, nullable=False, default=0.0)
    locked_until = Column(Float, nullable=False, default=0.0)


class SecurityAlertCounter(Base):
    """Failure counts and alert claims for suspicious-login detection (services/security_alerts.py), shared by every
    worker. subject: a typed name's keyed fingerprint, an account id, or "*" for hospital-wide. Unix seconds."""

    __tablename__ = "security_alert_counters"

    rule = Column(String, primary_key=True)  # sign_in_failed | mfa_failed | account_failures | mfa_failures | password_spraying
    subject = Column(String, primary_key=True)
    window_start = Column(Float, nullable=False, default=0.0)
    failures = Column(Integer, nullable=False, default=0)
    last_at = Column(Float, nullable=False, default=0.0)
    last_alert_at = Column(Float, nullable=False, default=0.0)


class UserNotice(Base):
    """An in-app notice to one staff member about their own sign-in security (services/user_notices.py, ASVS 6.3.5,
    6.3.7): a credential change (kind = its audit action) or failed attempts on their account (count). Shown only to
    its owner. Never a password, code, address or browser detail."""

    __tablename__ = "user_notices"

    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)
    actor = Column(String)  # self | admin | operator, for a credential change
    count = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False)
    last_at = Column(DateTime, nullable=False)
    dismissed_at = Column(DateTime)


class CareTeamAssignment(Base):
    """Phase 4 care-team access (services/care_team.py, log only for now): one person may see a patient because of a
    patient assignment, an encounter assignment, or a ward assignment (patients with an active stay there).
    kind: primary | cross_cover. ends_at None: until revoked."""

    __tablename__ = "care_team_assignments"

    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    scope = Column(String, nullable=False)  # patient | encounter | ward
    target = Column(String, nullable=False)  # the patient id, encounter id or ward name
    kind = Column(String, nullable=False, default="primary")
    starts_at = Column(DateTime, nullable=False)
    ends_at = Column(DateTime)
    granted_by = Column(String, nullable=False)
    reason = Column(Text)
    created_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime)


class BreakGlassAccess(Base):
    """Emergency access to one patient outside the care team, with a reason; audited and alerted, time-limited."""

    __tablename__ = "break_glass_access"

    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    patient_id = Column(String, nullable=False)
    reason = Column(Text, nullable=False)
    started_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    reviewed_by = Column(String)  # the Admin who reviewed it afterwards (D-AZ-15: within 24 hours)
    reviewed_at = Column(DateTime)


class PatientRead(Base):
    """Who opened which patient's record, through which route, to the minute (AZ-06, D-AZ-09), and the break-glass
    declaration in force, if any. Append-only for the application login; nothing deletes these rows until the
    hospital approves a retention period. No IP address or User-Agent."""

    __tablename__ = "patient_reads"

    user_id = Column(String, primary_key=True)
    patient_id = Column(String, primary_key=True)
    route = Column(String, primary_key=True)  # method and route template, never the request's own path
    read_at = Column(DateTime, primary_key=True)  # to the minute
    break_glass_id = Column(String, primary_key=True, default="")  # "" outside break-glass


class CareTeamObservation(Base):
    """Log mode: a person opened a patient that care-team rules would have refused (no assignment, no break-glass).
    One row per person and patient, kept in the database so no patient id goes to the logs."""

    __tablename__ = "care_team_observations"

    user_id = Column(String, primary_key=True)
    patient_id = Column(String, primary_key=True)
    first_seen = Column(DateTime, nullable=False)
    last_seen = Column(DateTime, nullable=False)
    hits = Column(Integer, nullable=False, default=1)


class RecentPatient(Base):
    """A patient a staff member opened (routes/recent_patients.py): one row per person and patient, its time moved
    forward on each view. IDs and a time only; the patient's details are read from the patient record."""

    __tablename__ = "recent_patients"

    user_id = Column(String, primary_key=True)
    patient_id = Column(String, primary_key=True)
    viewed_at = Column(DateTime, nullable=False)


class Encounter(Base):
    __tablename__ = "encounters"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False, index=True)
    kind = Column(String, default="IPD")
    ward = Column(String)
    bed = Column(String)
    attending = Column(String)
    admitted_at = Column(DateTime)
    discharged_at = Column(DateTime)
    status = Column(String, default="active")
    created_at = Column(DateTime, default=utcnow)


class TimelineEvent(Base):
    __tablename__ = "timeline_events"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False, index=True)
    encounter_id = Column(String, nullable=True, index=True)
    type = Column(String, nullable=False)
    subtype = Column(String)
    title = Column(String, nullable=False)
    body_text = Column(Text)
    payload = Column(JSON, default=dict)
    source = Column(String, default="seed")
    author_type = Column(String, default="system")
    author_name = Column(String, default="System")
    status = Column(String, default="approved")
    confidence = Column(Float)
    supersedes_event_id = Column(String)
    occurred_at = Column(DateTime, default=utcnow)
    created_at = Column(DateTime, default=utcnow)
    approved_by = Column(String)
    approved_at = Column(DateTime)
    document_id = Column(String)


class Draft(Base):
    __tablename__ = "drafts"

    id = Column(String, primary_key=True)
    feature = Column(String, nullable=False, index=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String)
    status = Column(String, default="draft_ready")
    content = Column(JSON, default=dict)
    schema_version = Column(String, default="v1")
    prompt_version = Column(String, default="v1")
    model = Column(String)
    llm_call_id = Column(String)
    evidence_event_ids = Column(TextArrayType, default=list)
    created_from_event_ids = Column(TextArrayType, default=list)
    edited_by = Column(String)
    approved_by = Column(String)
    rejected_reason = Column(String)
    committed_event_id = Column(String)
    idempotency_key = Column(String)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow)


class Task(Base):
    __tablename__ = "tasks"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String)
    title = Column(String, nullable=False)
    detail = Column(Text)
    status = Column(String, default="proposed")
    priority = Column(String, default="routine")
    due_at = Column(DateTime)
    owner = Column(String)
    source_event_id = Column(String)
    accepted_from_draft_id = Column(String)
    completed_at = Column(DateTime)
    created_by = Column(String)
    created_at = Column(DateTime, default=utcnow)
    assigned_to = Column(String)
    assigned_at = Column(DateTime)
    assigned_by = Column(String)
    acknowledged_at = Column(DateTime)
    acknowledged_by = Column(String)
    escalation_level = Column(Integer, default=0)
    escalated_at = Column(DateTime)
    escalation_reason = Column(Text)
    # Ward-round tasking: what kind of work, which role it is for, and its place in the queue.
    category = Column(String, default="general")
    assignee_role = Column(String)
    queue_rank = Column(Integer, default=0)
    completion_event_id = Column(String)
    # AZ-10: the registered staff member the task was given to, by user id (None for a name outside the directory).
    assigned_user_id = Column(String)


class Alert(Base):
    __tablename__ = "alerts"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String)
    rule_id = Column(String, nullable=False)
    dedupe_key = Column(String, unique=True)
    severity = Column(String, default="warning")
    status = Column(String, default="open")
    title = Column(String, nullable=False)
    explanation = Column(Text)
    recommended_action = Column(Text)
    evidence_event_ids = Column(TextArrayType, default=list)
    acknowledged_by = Column(String)
    dismissed_by = Column(String)
    dismissal_reason = Column(Text)
    dismissal_category = Column(String)
    resolution = Column(Text)
    created_at = Column(DateTime, default=utcnow)
    resolved_at = Column(DateTime)


class Document(Base):
    __tablename__ = "documents"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String)
    filename = Column(String)
    mime = Column(String)
    path = Column(RelativeFilePathType)
    image_kind = Column(String, default="file")
    doc_type = Column(String, default="lab_report")
    ocr_status = Column(String, default="pending")
    raw_text = Column(Text)
    extracted = Column(JSON, default=dict)
    uploaded_by = Column(String)
    uploaded_at = Column(DateTime, default=utcnow)
    confirmed_by = Column(String)
    confirmed_at = Column(DateTime)


class StoredFile(Base):
    """The bytes of an uploaded or generated file. ``key`` is the relative path the file used to have
    under UPLOADS_DIR (for example ``notes/evt_x.html``); Document.path and intake metadata hold it."""

    __tablename__ = "stored_files"

    key = Column(String, primary_key=True)
    mime = Column(String)
    # Deferred: the bytes are read only when asked for (file_store.get), never by loading the row.
    # Empty only for an object row (storage == "object"): then the bytes are an encrypted object, see file_store.
    content = deferred(Column(LargeBinary))
    size_bytes = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=utcnow)
    # "db" (bytes in `content`, every file until Phase 7) or "object" (read from object_key, decrypted with enc_key_id).
    storage = Column(String, nullable=False, default="db", server_default="db")
    object_key = Column(String)
    enc_key_id = Column(String)
    # Set by the migration utility once an encrypted copy has been read back and checked.
    verified_at = Column(DateTime)


# An existing SQLite database gets the new columns; its old NOT NULL on `content` cannot be altered there, so
# object storage on SQLite needs a fresh database (it is for development and tests; PostgreSQL migrates 0012).
register_columns("stored_files", {"storage": "VARCHAR NOT NULL DEFAULT 'db'", "object_key": "VARCHAR",
                                  "enc_key_id": "VARCHAR", "verified_at": "DATETIME"})


class DocumentRequest(Base):
    __tablename__ = "document_requests"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String)
    request_type = Column(String, default="records")
    records_requested = Column(JSON, default=list)
    recipient = Column(String)
    justification = Column(Text)
    due_at = Column(DateTime)
    status = Column(String, default="draft")
    matched_document_id = Column(String)
    draft_id = Column(String)
    created_at = Column(DateTime, default=utcnow)
    approved_by = Column(String)


class InvestigationRequest(Base):
    __tablename__ = "investigation_requests"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String)
    request_type = Column(String, default="laboratory")
    study = Column(String)
    indication = Column(Text)
    diagnosis = Column(Text)
    allergies_to_verify = Column(JSON, default=list)
    priority = Column(String, default="routine")
    instructions = Column(Text)
    status = Column(String, default="approved")
    draft_id = Column(String)
    approved_by = Column(String)
    created_at = Column(DateTime, default=utcnow)
    exported_at = Column(DateTime)
    source_event_id = Column(String)


class Referral(Base):
    __tablename__ = "referrals"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String)
    specialty = Column(String)
    specialist = Column(String)
    question = Column(Text)
    history = Column(Text)
    urgency = Column(String, default="routine")
    status = Column(String, default="sent")
    draft_id = Column(String)
    approved_by = Column(String)
    sent_at = Column(DateTime)
    acknowledged_at = Column(DateTime)
    completed_at = Column(DateTime)
    response_summary = Column(Text)
    consult_event_id = Column(String)
    created_at = Column(DateTime, default=utcnow)


class BillLineItem(Base):
    __tablename__ = "bill_line_items"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String)
    code = Column(String)
    description = Column(String)
    amount = Column(Float, default=0)
    expected_amount = Column(Float)
    billed_at = Column(DateTime, default=utcnow)
    documentation_event_ids = Column(TextArrayType, default=list)


class ClaimReview(Base):
    __tablename__ = "claim_reviews"

    id = Column(String, primary_key=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String)
    status = Column(String, default="draft")
    prepared_at = Column(DateTime)
    reviewed_by = Column(String)
    created_at = Column(DateTime, default=utcnow)


class LLMCall(Base):
    __tablename__ = "llm_calls"

    id = Column(String, primary_key=True)
    feature = Column(String, nullable=False)
    prompt_version = Column(String, default="v1")
    prompt_hash = Column(String)
    model = Column(String)
    temperature = Column(Float, default=0.1)
    context_hash = Column(String)
    request_json = Column(JSON, default=dict)
    response_json = Column(JSON, default=dict)
    status = Column(String, default="ok")
    validation_errors = Column(JSON, default=list)
    latency_ms = Column(Integer, default=0)
    input_tokens = Column(Integer, default=0)
    output_tokens = Column(Integer, default=0)
    mode = Column(String, default="cached")
    created_at = Column(DateTime, default=utcnow)


class AuditEntry(Base):
    __tablename__ = "audit_entries"

    id = Column(String, primary_key=True)
    actor_type = Column(String, default="user")
    actor_name = Column(String)
    action = Column(String, nullable=False)
    entity_type = Column(String)
    entity_id = Column(String)
    patient_id = Column(String)
    before = Column(JSON, default=dict)
    after = Column(JSON, default=dict)
    meta = Column(JSON, default=dict)
    created_at = Column(DateTime, default=utcnow)
    # Hash chain (audit_chain.py). NULL on entries written before it existed: legacy, unchained history.
    seq = Column(BigInteger)
    prev_hash = Column(LargeBinary)
    row_hash = Column(LargeBinary)


class CreditAccount(Base):
    __tablename__ = "credit_account"

    id = Column(String, primary_key=True)
    pack_size = Column(Integer, default=5000)
    balance = Column(Integer, default=5000)
    updated_at = Column(DateTime, default=utcnow)


class CreditEntry(Base):
    __tablename__ = "credit_ledger"

    id = Column(String, primary_key=True)
    operation = Column(String, nullable=False)
    units = Column(Integer, nullable=False)
    balance_after = Column(Integer, nullable=False)
    feature = Column(String)
    mode = Column(String)
    llm_call_id = Column(String)
    patient_id = Column(String)
    actor = Column(String)
    created_at = Column(DateTime, default=utcnow)

from . import audit_chain  # noqa: E402,F401  (registers the audit hash-chain hook)
