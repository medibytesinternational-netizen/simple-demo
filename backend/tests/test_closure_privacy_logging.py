"""Closure audit, 30 Dec 2026: what the logs may not say.

* The web server's access log keeps no client address (no IP is stored) and never names a patient: identifiers after
  /patients/, /recent-patients/ and /break-glass/ are masked and the query string is dropped.
* A care-team observation that fails in log mode is reported (account and error class), not silently lost.
"""

from __future__ import annotations

import dataclasses
import json
import logging

from app.config import settings
from app.main import AccessLogPrivacy
from app.services import care_team, security_events

from .helpers import JUNIOR, user


def _access_line(path: str) -> str:
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                               ("10.1.2.3:51234", "GET", path, "1.1", 200), None)
    assert AccessLogPrivacy().filter(record)
    return record.getMessage()


def test_the_access_log_keeps_no_client_address_patient_id_or_query():
    line = _access_line("/api/patients/pat_ravi/timeline?patient_id=pat_ravi&q=Ravi")
    assert line == '- - "GET /api/patients/{id}/timeline HTTP/1.1" 200'
    assert "10.1.2.3" not in line and "pat_ravi" not in line and "Ravi" not in line


def test_the_access_log_masks_break_glass_and_keeps_other_paths():
    assert "pat_ravi" not in _access_line("/api/care-team/break-glass/pat_ravi")
    assert _access_line("/api/patients/new") == '- - "GET /api/patients/new HTTP/1.1" 200'  # a page, not an id
    assert _access_line("/api/health") == '- - "GET /api/health HTTP/1.1" 200'


def test_every_route_that_names_a_patient_in_its_path_is_masked():
    from app.routes import MODULE_ROUTERS

    paths = {"/api" + route.path for router in MODULE_ROUTERS for route in router.routes if "{patient_id}" in route.path}
    assert "/api/recent-patients/{patient_id}" in paths and "/api/care-team/break-glass/{patient_id}" in paths
    for path in paths:
        assert "pat_ravi" not in _access_line(path.replace("{patient_id}", "pat_ravi")), path


def test_the_filter_is_installed_on_the_web_servers_access_logger():
    assert any(isinstance(f, AccessLogPrivacy) for f in logging.getLogger("uvicorn.access").filters)


def test_a_failed_care_team_observation_is_reported_without_the_patient(client, monkeypatch):
    monkeypatch.setattr(care_team, "settings", dataclasses.replace(settings, care_team_mode="log"))

    def broken(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(care_team, "access_reason", broken)
    grabbed: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            grabbed.append(record.getMessage())

    handler = Grab()
    security_events.log.addHandler(handler)
    try:
        assert client.get("/api/patients/pat_ravi/timeline", headers=user(JUNIOR)).status_code == 200  # never refused
    finally:
        security_events.log.removeHandler(handler)
    [event] = [json.loads(line) for line in grabbed if '"care_team_observe_failed"' in line]
    assert event["account"] == JUNIOR and event["outcome"] == "not_recorded:RuntimeError"
    assert "pat_ravi" not in json.dumps(event) and "database unavailable" not in json.dumps(event)
