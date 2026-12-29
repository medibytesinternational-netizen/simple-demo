"""Authorization roadmap Phase 6: the role x route matrix, generated from the served routes (no hand-kept list).

For every route guarded by ``require(action)``, every role outside ``identity.PERMISSIONS[action]`` is refused with
403 before the handler runs (function-level authorization, BFLA), and the refusal is the role rule (or, for the
system-only actions no staff role holds, the system-link rule). The patient is real and named, so the patient gate
passes and the refusal can only come from the permission table. Routes without ``require`` are covered by test_route_authorization.NO_REQUIRE and their own tests.
"""

from __future__ import annotations

import json
import logging
import re

import pytest

from app.services import identity, security_events

from .helpers import user
from .test_route_authorization import ROUTES, _actions

ROLE_USERS = {identity.ADMIN: "u_meera", identity.SENIOR: "u_arjun", identity.JUNIOR: "u_kiran", identity.NURSE: "u_anita"}
CASES = [(method, path, role, sorted(_actions(route)))
         for method, path, route in ROUTES if _actions(route)
         for role in ROLE_USERS if not any(role in identity.PERMISSIONS[a] for a in _actions(route))]


def test_the_matrix_covers_every_role_and_guarded_route():
    assert set(ROLE_USERS) == set(identity.ROLE_LABELS)
    guarded = [(m, p) for m, p, route in ROUTES if _actions(route)]
    assert len(guarded) > 40 and len(CASES) > len(guarded)
    for method, path, route in ROUTES:  # an action nobody holds would make the route dead
        for action in _actions(route):
            assert identity.PERMISSIONS[action], f"{method} {path}: nobody holds {action}"


@pytest.fixture()
def lines():
    grabbed: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            grabbed.append(record.getMessage())

    handler = Grab()
    security_events.log.addHandler(handler)
    security_events.reset()
    yield lambda: [json.loads(line) for line in grabbed]
    security_events.log.removeHandler(handler)


@pytest.mark.parametrize("method, path, role, actions", CASES, ids=[f"{r}-{m}-{p}" for m, p, r, _ in CASES])
def test_a_role_without_the_action_is_refused_before_the_handler(_client, lines, method, path, role, actions):
    url = re.sub(r"\{patient_id\}", "pat_ravi", path)
    url = re.sub(r"\{[^}]+\}", "x_missing", url)
    headers = {**user(ROLE_USERS[role]), "X-Patient-Id": "pat_ravi"}
    response = _client.request(method, url, headers=headers, json={})
    assert response.status_code == 403, f"{role} {method} {path}: {response.status_code} {response.text[:120]}"
    denied = [e for e in lines() if e["event"] == "access_denied"]
    nobody = not any(identity.PERMISSIONS[a] - {identity.SYSTEM_ROLE} for a in actions)  # system-link only
    assert denied and denied[-1]["rule"] == ("system_link" if nobody else "role"), denied
    assert denied[-1]["action"] in actions, denied
