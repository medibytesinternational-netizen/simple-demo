"""AUD-07: billing and audit data follow the permission table.

revenue_work (billing) and view_audit (audit entries) belong to the Admin alone. The three billing GET routes had
no check, and the dashboards sent recent audit entries (which can hold before/after note text) to the Senior.
"""

from __future__ import annotations

import pytest

from .helpers import ADMIN, JUNIOR, NURSE, SENIOR, user

BILLING_READS = ["/api/revenue/claim-prep", "/api/revenue/claim-prep/pack.html", "/api/revenue/leakage"]
DASHBOARDS = ["/api/dashboard", "/api/hospital/dashboard"]


@pytest.mark.parametrize("path", BILLING_READS)
def test_the_admin_reads_billing(client, path):
    assert client.get(path, headers=user(ADMIN)).status_code == 200


@pytest.mark.parametrize("who", [SENIOR, JUNIOR, NURSE])
@pytest.mark.parametrize("path", BILLING_READS)
def test_nobody_else_reads_billing(client, path, who):
    response = client.get(path, headers=user(who))
    assert response.status_code == 403, response.text
    assert "may not revenue work" in response.json()["detail"]


def test_billing_stays_closed_to_someone_not_signed_in(client):
    for path in BILLING_READS:
        assert client.get(path, headers={"X-User-Id": ""}).status_code in (401, 403)


@pytest.mark.parametrize("path", DASHBOARDS)
def test_the_admin_dashboard_still_lists_recent_audit(client, path):
    body = client.get(path, headers=user(ADMIN)).json()
    assert body["recent_audit"], "the Admin's dashboard shows the latest audit entries"


@pytest.mark.parametrize("path", DASHBOARDS)
def test_the_seniors_dashboard_carries_no_audit_entries(client, path):
    response = client.get(path, headers=user(SENIOR))
    assert response.status_code == 200  # the Senior keeps the dashboard (view_dashboard)
    assert response.json()["recent_audit"] == []


def test_the_senior_keeps_the_rest_of_the_dashboard(client):
    admin = client.get("/api/dashboard", headers=user(ADMIN)).json()
    senior = client.get("/api/dashboard", headers=user(SENIOR)).json()
    assert {k: v for k, v in senior.items() if k != "recent_audit"} == {k: v for k, v in admin.items() if k != "recent_audit"}
