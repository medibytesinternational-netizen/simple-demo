"""Authorization decisions in one place (authorization roadmap, Phase 1).

Every enforcement point asks this module, and every refusal is recorded here:

* ``require(action)`` and ``can(action)`` in identity.py: the role check against ``PERMISSIONS`` (``decide``), or the
  hospital system link for system-only actions (``decide_system_link``);
* ``require_browsable_patient``: the patient the request names must be registered (``decide_patient``);
* checks inside handlers and services (draft steps, critical alerts, own tasks, another patient's record): they keep
  their own rule and refuse through ``refuse``, so the refusal is recorded the same way.

Phase 1 changes no answer: who may do what is still ``PERMISSIONS``, and each refusal keeps its status and message.
Default deny: an unknown action raises (``KeyError``), and no actor means no access. The care-team check stays
``care_team.observe`` (log only) until its own phase.

A refusal writes one ``access_denied`` security event: account id, role, action, rule, status, method, the route
*template* (``/api/patients/{patient_id}/state``, never the path itself, which can carry a patient id) and the request
id. Never the message, a name, a patient id, a query string, a cookie or a token. Repeats of one (account, rule,
action, route) are written once a minute at most, so a flood of refusals cannot flood the log, and logging can never
change the answer (security_events.record_access_denied swallows every error).
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, Request

from . import identity, security_events

# Rules: which check refused. Fixed words, so the log can be counted by rule.
ROLE = "role"  # the role does not hold the action (PERMISSIONS)
SYSTEM_LINK = "system_link"  # a system-only action without the hospital system link and its secret
PATIENT_UNAVAILABLE = "patient_unavailable"  # the named patient is not registered
OTHER_PATIENT_RECORD = "other_patient_record"  # a record or consultation of another patient (answered 404)
DRAFT_STEP = "draft_step"  # the role may not take this step on this type of draft
OWN_TASK = "own_task"  # a task given to someone else
OWN_ACCOUNT = "own_account"  # an Admin recovery step on their own account
OPERATOR_ONLY = "operator_only"  # in-app recovery of a Senior or Admin account (D-AZ-06: operator only)
CARE_TEAM_ROLE = "care_team_role"  # break-glass by a role outside CARE_TEAM_ROLES


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str
    action: str | None = None


def decide(action: str, user: identity.User | None = None) -> Decision:
    """May this person (the acting one by default) do ``action``? Unknown action: KeyError (fail closed)."""
    roles = identity.PERMISSIONS[action]
    return Decision((user or identity.acting_user()).role in roles, ROLE, action)


def decide_system_link(action: str, request: Request) -> Decision:
    """A system-only action: the request must name a known system actor and carry the link's secret."""
    actor = identity.SYSTEM_ACTORS.get(request.headers.get(identity.SYSTEM_ACTOR_HEADER) or "")
    return Decision(bool(actor) and identity.system_secret_ok(request), SYSTEM_LINK, action)


def decide_patient(patient_id: str | None) -> Decision:
    """May a clinical route open this patient? Today: only that the patient is registered (assessment AZ-01)."""
    return Decision(patient_id is None or identity.is_browsable(patient_id), PATIENT_UNAVAILABLE)


def record(rule: str, *, action: str | None = None, status: int = 403) -> None:
    """Record a refusal that the caller answers itself (a service raising its own error)."""
    security_events.record_access_denied(rule=rule, action=action, status=status, account=_actor_id(),
                                         role=_actor_role(), route=_route_template())


def refuse(rule: str, message: str, *, action: str | None = None, status: int = 403,
           headers: dict | None = None) -> HTTPException:
    """Record a refusal and return the HTTPException to raise; the answer is exactly the caller's."""
    record(rule, action=action, status=status)
    return HTTPException(status, message, headers=headers)


def enforce(decision: Decision, message: str, *, status: int = 403) -> None:
    """Raise the recorded refusal unless the decision allows."""
    if not decision.allowed:
        raise refuse(decision.rule, message, action=decision.action, status=status)


def _actor():
    try:
        return identity.acting_user()
    except HTTPException:
        return None


def _actor_id() -> str | None:
    actor = _actor()
    return actor.id if actor else None


def _actor_role() -> str | None:
    actor = _actor()
    return actor.role if actor else None


def _route_template() -> str | None:
    """The matched route's path template, or None before routing (never the request's own path)."""
    scope = identity.request_scope()
    # FastAPI keeps the full template (with the /api prefix) on the effective route; the plain route lacks the prefix.
    route = (scope.get("fastapi") or {}).get("effective_route_context") or scope.get("route")
    return getattr(route, "path", None)
