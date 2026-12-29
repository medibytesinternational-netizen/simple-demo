from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import UserFacingError
from .identity import TASK_ASSIGNEES, acting_name, can, current_patient_id
from . import policy
from ..db import utcnow
from ..models import (
    Draft,
    Encounter,
    LLMCall,
    Patient,
    Task,
    TimelineEvent,
)
from ..repositories.base import in_this_hospital
from ..schemas import FEATURE_MODELS
from .row_lock import lock_row
from .approval import AFTER_COMMIT, AFTER_EVENT, PAYLOAD_BUILDERS, VALIDATORS, ApprovalContext
from .timeline import LOCKED_FEATURES, add_audit, add_event, new_id, require_open_encounter

FEATURE_EVENT_TYPES = {
    "F1": "consult_note",
    "F2": "admission_note",
    "F3": "round_note",
    "F4": "progress_note",
    "F6": "reconciliation",
    "F7": "icu_flow_sheet",
    "F9": "discharge_summary",
    "F10": "investigation_request",
    "F11": "referral",
    "F12": "claim_review",
    "F13": "revenue_review",
}
FEATURE_TITLES = {
    "F1": "Consultation note",
    "F2": "Admission assessment",
    "F3": "Round handover",
    "F4": "Daily progress note",
    "F6": "Medication reconciliation",
    "F7": "ICU flow sheet",
    "F9": "Discharge summary",
    "F10": "Investigation and radiology request",
    "F11": "Smart referral",
    "F12": "Claim pack review",
    "F13": "Revenue leakage review",
}
SUPERSEDING_TYPES = {
    "consult_note",
    "admission_note",
    "round_note",
    "progress_note",
    "nursing_summary",
    "icu_flow_sheet",
    "investigation_review",
    "referral",
}


def _collect_evidence(content: Any) -> list[str]:
    found: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"source_event_ids", "evidence_event_ids"} and isinstance(item, list):
                    found.extend(str(entry) for entry in item if str(entry).startswith("evt_"))
                elif key == "source_event_id" and isinstance(item, str) and item.startswith("evt_"):
                    found.append(item)
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(content)
    return list(dict.fromkeys(found))


REFERENCED_EVENT_MISSING = "Referenced event not found"
REJECTED_IS_FINAL = "This draft was rejected and is final. Generate a new draft to make a correction."


def refuse_if_rejected(draft: Draft, step: str) -> None:
    """A rejection is final (AZ-03, D-AZ-P4-2): 409, recorded as a refusal, never a normal audit entry."""
    if draft.status == "rejected":
        raise policy.refuse(policy.DRAFT_STEP, REJECTED_IS_FINAL, action=step, status=409)


def _own_events(db: Session, patient_id: str, ids: list[str]) -> set[str]:
    """Which of these event ids belong to the patient: one query."""
    if not ids:
        return set()
    return set(db.scalars(select(TimelineEvent.id).where(
        TimelineEvent.id.in_(ids), TimelineEvent.patient_id == patient_id, *in_this_hospital(TimelineEvent))))


def require_own_events(db: Session, patient_id: str, ids: list[str]) -> None:
    """A browser write may reference only the patient's own events (authorization AZ-18). An unknown id and another
    patient's id get the same answer, so the refusal never tells whether an event exists."""
    ids = list(dict.fromkeys(ids))
    if ids and len(_own_events(db, patient_id, ids)) != len(ids):
        policy.record(policy.OTHER_PATIENT_RECORD, status=400)  # answered as a UserFacingError (400)
        raise UserFacingError(REFERENCED_EVENT_MISSING)


def _only_events(value: Any, keep: set[str]) -> Any:
    """``value`` with every evt_ reference outside ``keep`` removed (the keys _collect_evidence reads)."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in {"source_event_ids", "evidence_event_ids"} and isinstance(item, list):
                out[key] = [e for e in item if not str(e).startswith("evt_") or str(e) in keep]
            elif key == "source_event_id" and isinstance(item, str) and item.startswith("evt_"):
                out[key] = item if item in keep else ""
            else:
                out[key] = _only_events(item, keep)
        return out
    if isinstance(value, list):
        return [_only_events(item, keep) for item in value]
    return value


def _flatten_text(value: Any) -> list[str]:
    lines: list[str] = []

    def walk(item: Any, key: str = "") -> None:
        if isinstance(item, dict):
            if "text" in item and isinstance(item["text"], str) and item["text"].strip():
                lines.append(item["text"].strip())
                return
            for sub_key, sub_item in item.items():
                if sub_key in {"source_event_ids", "source_segment_ids", "evidence_event_ids", "bbox"}:
                    continue
                if isinstance(sub_item, (str, int, float)) and sub_key in {
                    "summary",
                    "heading",
                    "title",
                    "explanation",
                    "description",
                    "drug",
                    "dose",
                    "route",
                    "frequency",
                    "value",
                    "name",
                    "request_type",
                    "recipient",
                    "study",
                    "diagnosis",
                    "specialty",
                    "specialist",
                    "urgency",
                    "instructions",
                }:
                    lines.append(str(sub_item))
                else:
                    walk(sub_item, sub_key)
        elif isinstance(item, list):
            for sub_item in item:
                walk(sub_item, key)

    walk(value)
    return list(dict.fromkeys(lines))


def _clear_generated_authorship(value: Any) -> Any:
    """Model output may never claim that a clinician authored a sentence."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "human_authored":
                value[key] = False
            else:
                _clear_generated_authorship(item)
    elif isinstance(value, list):
        for item in value:
            _clear_generated_authorship(item)
    return value


def _next_created_at(db: Session, patient_id: str, feature: str) -> datetime:
    """Now, but never before the patient's latest draft of this feature.

    The demo clock restarts from a fixed time with the server, so "now" can be earlier than a draft
    written before a restart. Lists show the newest draft first; this keeps that order true.
    """
    latest = db.scalar(
        select(Draft.created_at)
        .where(Draft.patient_id == patient_id, Draft.feature == feature)
        .order_by(Draft.created_at.desc())
    )
    now = utcnow()
    return latest + timedelta(microseconds=1) if latest and latest >= now else now


def _admission_content(
    db: Session, patient: Patient, encounter: Encounter, content: dict[str, Any], *, include_opd_fill: bool = True
) -> dict[str, Any]:
    """Admission format: record headings, the recording first, the signed OPD report for the gaps,
    and every known allergy listed for the doctor to verify before signing."""
    from .admission import ADMIT_FORMAT, admission_header, latest_opd_report, merge_with_opd

    opd = latest_opd_report(db, patient.id) if include_opd_fill else None
    merged = merge_with_opd({**content, "format": ADMIT_FORMAT}, opd)
    merged["header"] = admission_header(patient, encounter, acting_name())
    if not merged.get("allergies_to_verify"):
        record = db.scalars(
            select(TimelineEvent).where(TimelineEvent.patient_id == patient.id, TimelineEvent.type == "allergy_record")
        ).first()
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in list(patient.allergies or []) + [str(c.get("text", "")) for c in merged.get("allergies") or [] if isinstance(c, dict)]:
            text = re.sub(r"^(food|drug|other)\s*:\s*", "", str(raw), flags=re.I).strip()
            if not text or re.match(r"(?i)no known", text):
                continue
            parts = re.split(r"\s+[—-]\s+", text, maxsplit=1)
            substance, reaction = parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")
            if substance.lower() in seen:
                continue
            seen.add(substance.lower())
            items.append({"substance": substance, "reaction": reaction,
                          "source_event_id": record.id if record else "", "verified": False})
        merged["allergies_to_verify"] = items
    return merged


def create_draft(
    db: Session,
    *,
    feature: str,
    patient: Patient,
    encounter: Encounter,
    content: dict[str, Any],
    llm_call: LLMCall | None = None,
    created_from_event_ids: list[str] | None = None,
    voice_template: bool = False,
) -> Draft:
    content = _clear_generated_authorship(content)
    if feature in LOCKED_FEATURES:
        require_open_encounter(encounter)
    if feature == "F1":
        # The OPD format's record headings come from registration and the visit, never from the model.
        from .opd import OPD_FORMAT, opd_header

        content = {**content, "format": OPD_FORMAT, "header": opd_header(patient, encounter, acting_name())}
    if feature == "F2":
        content = _admission_content(db, patient, encounter, content, include_opd_fill=not voice_template)
    if feature == "F4" and content.get("format") == "progress_v2":
        from .progress import default_role, header

        role = content.get("role") if content.get("role") in ("doctor", "nurse") else default_role()
        content = {**content, "role": role, "header": header(patient, encounter)}
    if feature == "F11" and content.get("format") == "referral_v2":
        from .referral_form import header, routing_fields

        content = {**content, "header": header(patient, encounter), **routing_fields(content)}
    # Generated content may name events that do not exist or are another patient's: quietly left out (AZ-18).
    content = _only_events(content, _own_events(db, patient.id, _collect_evidence(content)))
    draft = Draft(
        id=new_id("drf"),
        feature=feature,
        patient_id=patient.id,
        encounter_id=encounter.id,
        status="draft_ready",
        content=content,
        schema_version="v1",
        prompt_version=llm_call.prompt_version if llm_call else "v1",
        model=llm_call.model if llm_call else "cached",
        llm_call_id=llm_call.id if llm_call else None,
        evidence_event_ids=_collect_evidence(content),
        created_from_event_ids=created_from_event_ids or [],
        created_at=_next_created_at(db, patient.id, feature),
        updated_at=utcnow(),
    )
    db.add(draft)
    db.flush()
    add_audit(
        db,
        "draft_created",
        "draft",
        draft.id,
        patient.id,
        actor_type="model",
        actor_name=llm_call.model if llm_call else "Cached demo generator",
        after={
            "feature": feature,
            "status": draft.status,
            "evidence_count": len(draft.evidence_event_ids),
        },
        meta={
            "mode": llm_call.mode if llm_call else "cached",
            "prompt_version": draft.prompt_version,
            "latency_ms": llm_call.latency_ms if llm_call else 0,
        },
    )
    return draft


def _progress_table(content: dict[str, Any] | None) -> str:
    """The table a daily progress note belongs to: "doctor" or "nurse". A missing or unknown role is the doctors'
    table, the same reading approval uses to pick the timeline event, so the permission and the write agree."""
    role = (content or {}).get("role")
    return role if role in ("doctor", "nurse") else "doctor"


def _keep_progress_table(draft: Draft, content: dict[str, Any]) -> dict[str, Any]:
    """A daily progress note stays in the table and format it was made with.

    Who may edit or approve it is decided from the draft as saved (may_act_on_draft): nurses sign the nurse table,
    the doctors' table needs a Senior. An edit or an approval replaces the saved content, so the `role` and `format`
    it sends must not be able to move the note to another table (a nurse signing into the doctors' table, which
    also raises investigation requests) or out of the progress-note rules. Only the fields the signer is shown are
    kept: a hidden plan would otherwise be signed unseen and print on the discharge report."""
    saved = draft.content or {}
    if draft.feature == "F4" and saved.get("format") == "progress_v2":
        from .progress import table_fields

        return {**table_fields(content), "format": "progress_v2", "role": _progress_table(saved)}
    return content


def update_draft(
    db: Session,
    draft: Draft,
    content: dict[str, Any],
    editor: str | None = None,
) -> Draft:
    lock_row(db, draft)  # AZ-13: a simultaneous approve or reject finishes first; the status is read after it
    if draft.status == "approved":
        raise UserFacingError("Approved drafts cannot be edited")
    refuse_if_rejected(draft, "edit")
    model_cls = FEATURE_MODELS.get(draft.feature)
    if model_cls:
        content = model_cls.model_validate(content).model_dump(mode="json")
    content = _keep_progress_table(draft, content)
    require_own_events(db, draft.patient_id, _collect_evidence(content))  # browser-sent references (AZ-18)
    before = {"status": draft.status, "content": draft.content}
    draft.content = content
    draft.status = "human_edited"
    draft.edited_by = acting_name()
    draft.evidence_event_ids = _collect_evidence(content)
    draft.updated_at = utcnow()
    add_audit(
        db,
        "draft_edited",
        "draft",
        draft.id,
        draft.patient_id,
        before=before,
        after={"status": draft.status, "content": content},
    )
    return draft


def revise_draft(db: Session, draft: Draft) -> Draft:
    """Start a correction of a signed note: a new draft with the signed content, ready to edit.

    The signed note stays on the timeline until the revision is signed; signing it supersedes the
    old entry (and, for F1, stores a newly formatted document). The old document is kept.
    """
    if draft.status != "approved":
        raise UserFacingError("Only a signed note can be revised; edit the draft instead")
    patient = db.get(Patient, draft.patient_id)
    encounter = db.get(Encounter, draft.encounter_id) if draft.encounter_id else None
    if not patient or not encounter:
        raise UserFacingError("Patient or encounter missing")
    open_revision = db.scalars(
        select(Draft).where(
            Draft.idempotency_key == f"revision_of:{draft.id}",
            Draft.status.in_(["draft_ready", "human_edited"]),
        )
    ).first()
    if open_revision:
        # Bring it back to the front of the list (it may have been made before a clock restart).
        open_revision.created_at = _next_created_at(db, draft.patient_id, draft.feature)
        return open_revision
    require_open_encounter(encounter)
    revision = Draft(
        id=new_id("drf"),
        feature=draft.feature,
        patient_id=draft.patient_id,
        encounter_id=draft.encounter_id,
        status="draft_ready",
        content=dict(draft.content or {}),
        schema_version=draft.schema_version,
        prompt_version=draft.prompt_version,
        model=draft.model,
        llm_call_id=draft.llm_call_id,
        evidence_event_ids=list(draft.evidence_event_ids or []),
        created_from_event_ids=list(draft.created_from_event_ids or []),
        idempotency_key=f"revision_of:{draft.id}",
        created_at=_next_created_at(db, draft.patient_id, draft.feature),
        updated_at=utcnow(),
    )
    db.add(revision)
    db.flush()
    add_audit(
        db,
        "draft_revision_started",
        "draft",
        revision.id,
        draft.patient_id,
        after={"revision_of": draft.id, "event_id": draft.committed_event_id},
    )
    return revision


def reject_draft(db: Session, draft: Draft, reason: str, actor: str | None = None) -> Draft:
    if len(reason.strip()) < 10:
        raise UserFacingError("A rejection reason of at least 10 characters is required")
    lock_row(db, draft)  # AZ-13: as approve_draft, so a simultaneous approve and reject cannot both win
    if draft.status == "approved":
        raise UserFacingError("Approved drafts cannot be rejected")
    refuse_if_rejected(draft, "reject")
    draft.status = "rejected"
    draft.rejected_reason = reason.strip()
    draft.updated_at = utcnow()
    add_audit(
        db,
        "draft_rejected",
        "draft",
        draft.id,
        draft.patient_id,
        actor_name=acting_name(),
        after={"reason": reason.strip()},
    )
    return draft


def _collect_segment_ids(value: Any) -> list[str]:
    found: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, dict):
            for key, sub in item.items():
                if key == "source_segment_ids" and isinstance(sub, list):
                    found.extend(str(entry) for entry in sub if entry)
                else:
                    walk(sub)
        elif isinstance(item, list):
            for sub in item:
                walk(sub)

    walk(value)
    return list(dict.fromkeys(found))


def _validate_citations(db: Session, content: dict[str, Any], draft: Draft | None = None) -> None:
    cited = _collect_evidence(content)
    if cited:
        existing = set(
            db.scalars(select(TimelineEvent.id).where(TimelineEvent.id.in_(cited))).all()
        )
        missing = [item for item in cited if item not in existing]
        if missing:
            raise UserFacingError(f"Unknown evidence event ids: {', '.join(missing[:5])}")

    # A segment id must exist in the transcript the draft was made from. Drafts that were not
    # made from a transcript (no created_from_event_ids) have none to check against.
    sources = list(draft.created_from_event_ids or []) if draft else []
    segment_ids = _collect_segment_ids(content)
    if not sources or not segment_ids:
        return
    known: set[str] = set()
    for event in db.scalars(select(TimelineEvent).where(TimelineEvent.id.in_(sources))).all():
        for segment in (event.payload or {}).get("segments") or []:
            if isinstance(segment, dict) and segment.get("segment_id"):
                known.add(str(segment["segment_id"]))
    unknown = [item for item in segment_ids if item not in known]
    if unknown:
        raise UserFacingError(f"Unknown transcript segment ids: {', '.join(unknown[:5])}")


def approve_draft(
    db: Session,
    draft: Draft,
    content: dict[str, Any] | None,
    override: dict[str, Any] | None = None,
) -> TimelineEvent | None:
    lock_row(db, draft)  # a second simultaneous approval waits here, then finds the note already signed
    if draft.status == "approved" and draft.committed_event_id:
        event = db.get(TimelineEvent, draft.committed_event_id)
        return event
    if draft.status == "rejected":
        raise UserFacingError("Rejected drafts cannot be approved")
    if draft.rejected_reason:  # rejected, then edited before AZ-03 made rejection final: still never signed (409)
        raise policy.refuse(policy.DRAFT_STEP, REJECTED_IS_FINAL, action="approve", status=409)

    # Who signs is the acting user, never a name sent by the client; the sign time is the server clock.
    approver = acting_name()
    if draft.feature in LOCKED_FEATURES and draft.encounter_id:
        locked_encounter = db.get(Encounter, draft.encounter_id)
        if locked_encounter:
            require_open_encounter(locked_encounter)
    if content is not None:
        model_cls = FEATURE_MODELS.get(draft.feature)
        if model_cls:
            content = model_cls.model_validate(content).model_dump(mode="json")
        draft.content = _keep_progress_table(draft, content)
    else:
        draft.content = _keep_progress_table(draft, draft.content or {})  # saved before the rule, or edited since
    payload = draft.content or {}
    _validate_citations(db, payload, draft)
    patient = db.get(Patient, draft.patient_id)
    encounter = db.get(Encounter, draft.encounter_id) if draft.encounter_id else None
    if not patient or not encounter:
        raise UserFacingError("Patient or encounter missing")
    ctx = ApprovalContext(db=db, draft=draft, payload=payload, patient=patient, encounter=encounter, approver=approver, override=override)
    for validate in VALIDATORS.get(draft.feature, []):
        validate(ctx)

    event_type = FEATURE_EVENT_TYPES.get(draft.feature, "note")
    title = FEATURE_TITLES.get(draft.feature, "Clinical note")
    daily_log = draft.feature == "F4" and payload.get("format") == "progress_v2"
    if daily_log:
        # A daily progress-notes row: doctor's or nurse's table, and every day's entry stays.
        from .progress import EVENT_TYPE, TITLE

        role = payload.get("role") if payload.get("role") in EVENT_TYPE else "doctor"
        event_type, title = EVENT_TYPE[role], TITLE[role]
    body_source = payload.get("report") if draft.feature == "F3" and payload.get("report") else payload
    body_text = "\n".join(_flatten_text(body_source))
    event_payload = dict(payload)
    event_payload["draft_id"] = draft.id

    for build in PAYLOAD_BUILDERS.get(draft.feature, []):
        build(ctx, event_payload)

    supersedes = None
    if event_type in SUPERSEDING_TYPES and not daily_log:
        previous = db.scalars(
            select(TimelineEvent)
            .where(
                TimelineEvent.patient_id == patient.id,
                TimelineEvent.encounter_id == encounter.id,
                TimelineEvent.type == event_type,
                TimelineEvent.status == "approved",
            )
            .order_by(TimelineEvent.occurred_at.desc())
        ).first()
        if previous:
            previous.status = "superseded"
            supersedes = previous.id

    event = add_event(
        db,
        patient_id=patient.id,
        encounter_id=encounter.id,
        type=event_type,
        subtype=draft.feature.lower(),
        title=title,
        body_text=body_text,
        payload=event_payload,
        source=draft.feature,
        author_type="model",
        # The author of the text is the model that wrote it; the clinician who signed is approved_by.
        author_name=f"{draft.model} ({draft.prompt_version})",
        status="approved",
        confidence=None,
        occurred_at=utcnow(),
        approved_by=approver,
        supersedes_event_id=supersedes,
    )
    for hook in AFTER_EVENT.get(draft.feature, []):
        hook(ctx, event)

    draft.status = "approved"
    draft.approved_by = approver
    draft.committed_event_id = event.id
    draft.updated_at = utcnow()

    for hook in AFTER_COMMIT.get(draft.feature, []):
        hook(ctx, event)

    add_audit(
        db,
        "draft_approved",
        "draft",
        draft.id,
        patient.id,
        actor_type="user",
        actor_name=approver,
        before={"status": "draft_ready"},
        after={
            "status": "approved",
            "event_id": event.id,
            "feature": draft.feature,
            "title": title,
        },
        meta={
            "model": draft.model,
            "prompt_version": draft.prompt_version,
            "evidence_event_ids": draft.evidence_event_ids,
            "human_edited": bool(draft.edited_by),
        },
    )
    add_audit(
        db,
        "timeline_committed",
        "timeline_event",
        event.id,
        patient.id,
        after={"type": event.type, "title": event.title, "source": event.source},
    )
    return event


def accept_tasks(
    db: Session,
    draft: Draft,
    indices: list[int],
    actor: str | None = None,
) -> list[Task]:
    if draft.feature != "F3":
        raise UserFacingError("Only round drafts produce proposed tasks")
    if draft.patient_id != current_patient_id():
        policy.record(policy.OTHER_PATIENT_RECORD, status=400)  # answered as a UserFacingError (400)
        raise UserFacingError("Draft not found")
    if draft.status != "approved":
        raise UserFacingError("Approve the ward-round report before assigning its tasks")
    proposed = (draft.content or {}).get("proposed_tasks", [])
    actor = acting_name()
    created: list[Task] = []
    now = utcnow()
    for index in dict.fromkeys(indices):
        if index < 0 or index >= len(proposed):
            continue
        item = proposed[index]
        existing = db.scalar(
            select(Task).where(
                Task.accepted_from_draft_id == draft.id,
                Task.title == item.get("title", ""),
            )
        )
        if existing:
            continue
        role = item.get("assignee_role")
        if role not in TASK_ASSIGNEES:
            role = "junior_doctor"
        assignee = TASK_ASSIGNEES[role]
        due_hours = int(item.get("due_in_hours", 24) or 24)
        task = Task(
            id=new_id("tsk"),
            patient_id=draft.patient_id,
            encounter_id=draft.encounter_id,
            title=item.get("title", "Round task")[:180],
            detail=item.get("detail", ""),
            status="accepted",
            priority=item.get("priority", "routine"),
            due_at=now + timedelta(hours=due_hours),
            owner=assignee.name,
            assigned_to=assignee.name,
            assigned_at=now,
            assigned_by=actor,
            assignee_role=role,
            source_event_id=draft.committed_event_id,
            accepted_from_draft_id=draft.id,
            created_by=actor,
            created_at=now,
        )
        db.add(task)
        created.append(task)
        add_audit(
            db,
            "task_accepted",
            "task",
            task.id,
            draft.patient_id,
            actor_name=actor,
            after={
                "title": task.title,
                "priority": task.priority,
                "assigned_to": task.assigned_to,
                "assignee_role": task.assignee_role,
                "due_at": task.due_at.isoformat(),
            },
            meta={"draft_id": draft.id, "proposed_index": index},
        )
    db.flush()
    return created


# Claim and leakage reviews are billing work that Admin signs off, not clinical notes.
REVENUE_DRAFTS = {"F12", "F13"}
REVENUE_EVENTS = {"billing", *(FEATURE_EVENT_TYPES[feature] for feature in REVENUE_DRAFTS)}  # their timeline entries, and the bill
DRAFT_STEPS = {"edit": "edit_draft", "approve": "approve_draft", "reject": "reject_draft"}


def may_act_on_draft(draft: Draft, step: str) -> bool:
    """Whether the acting user may edit, approve or reject this draft; the permission depends on its type."""
    content = draft.content or {}
    if draft.feature in REVENUE_DRAFTS:
        return can("revenue_work")
    if draft.feature == "F11":
        # Referral drafts follow refer on every route, as /referrals/form does (D-AZ-12, clinical lead approved):
        # no side door to edit what the Senior signs.
        return can("refer")
    if draft.feature == "F9" and step == "approve":
        return can("sign_discharge")
    if draft.feature == "F4" and content.get("format") == "progress_v2":
        from . import progress

        table = _progress_table(content)
        # Writers edit their own table; nurses also sign the nurse table; doctors' rows need the Senior's approval.
        if (step == "edit" or table == "nurse") and progress.may_write(table):
            return True
    return can(DRAFT_STEPS[step])


def draft_to_dict(draft: Draft) -> dict[str, Any]:
    return {
        "allowed_steps": [step for step in DRAFT_STEPS if may_act_on_draft(draft, step)],
        "id": draft.id,
        "feature": draft.feature,
        "patient_id": draft.patient_id,
        "encounter_id": draft.encounter_id,
        "status": draft.status,
        "content": draft.content,
        "schema_version": draft.schema_version,
        "prompt_version": draft.prompt_version,
        "model": draft.model,
        "llm_call_id": draft.llm_call_id,
        "evidence_event_ids": draft.evidence_event_ids or [],
        "created_from_event_ids": draft.created_from_event_ids or [],
        "edited_by": draft.edited_by,
        "approved_by": draft.approved_by,
        "rejected_reason": draft.rejected_reason,
        "committed_event_id": draft.committed_event_id,
        "created_at": draft.created_at.isoformat(),
        "updated_at": draft.updated_at.isoformat(),
    }
