"""Each shipped scenario, run headless by real Locust against the local mock API.

Request counts are pinned to the browser waterfalls the scenarios replay, so a
dropped or duplicated call in a refactor fails here.
"""

import pytest
from mock_api import DAY2_SECRET, MCP_KEY, MCP_SECRET, mock_api, run_scenario

pytestmark = pytest.mark.e2e


def count(rows, name):
    return int(rows[name]["Request Count"])


def assert_clean(proc, rows):
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert rows, proc.stderr[-3000:]
    assert rows["Aggregated"]["Failure Count"] == "0", proc.stderr[-3000:]


def test_inventory(tmp_path):
    with mock_api() as (url, hits):
        proc, rows = run_scenario(
            "inventory", tmp_path, url,
            {"load": {"iterations": 2}, "inventory": {"drilldown_think_time_min": 0, "drilldown_think_time_max": 0}},
            users=2,
        )
    assert_clean(proc, rows)
    # Shipped config: 3 summary_types, 2 filter_resource_types, 7 drilldown_resource_types,
    # batch_a_enabled=true. Per iteration, each summary type fires once in Batch A plus
    # once in Batch B and once in Batch C per filter_resource_types entry (2 filters ->
    # 1 + 2*(1+1) = 5 times/iteration). 2 users x 2 iterations x 5 = 20.
    for summary_type in ("by-account", "by-region", "by-resourcetype"):
        assert count(rows, f"[Inventory] inventory-summary ({summary_type})") == 20
    # Batch A only -> 1/iteration -> 2 users x 2 iterations = 4.
    assert count(rows, "[Inventory] resources") == 4
    # Batch A (1) + Batch C once per filter (2) = 3/iteration -> 2 users x 2 iterations x 3 = 12.
    assert count(rows, "[Inventory] resource-governance-summary") == 12
    # Batch D fires once per drilldown type per iteration -> 2 users x 2 iterations = 4 each.
    for resource_type in ("Instance", "Image", "Workspace", "NotebookInstance", "Volume", "Snapshot", "S3"):
        assert count(rows, f"[Inventory] resources_paginated ({resource_type})") == 4
    assert count(rows, "[Auth] /auth/signin") == 2
    reports = list(tmp_path.glob("custom_inventory_*.html"))
    assert len(reports) == 1
    assert "inventory-summary (by-region)" in reports[0].read_text(encoding="utf-8")


def test_cost_dashboard(tmp_path):
    overrides = {"cost_dashboard": {
        "preset_think_time_min": 0, "preset_think_time_max": 0,
        "date_range_presets": [{"label": "30d", "days_back": 30}, {"label": "7d", "days_back": 7}],
    }}
    with mock_api() as (url, _hits):
        proc, rows = run_scenario("cost_dashboard", tmp_path, url, overrides)
    assert_clean(proc, rows)
    # Batch 2 runs for the unfiltered pass + 2 presets; batch 4 for the 2 presets.
    assert count(rows, "[Cost] cost-dashboard") == 1
    assert count(rows, "[Cost] cost-summary (by-account)") == 3
    assert count(rows, "[Cost] cost-by-charge-type") == 3
    assert count(rows, "[Cost] lookup-tag-keys") == 1
    assert count(rows, "[Cost] spend-trend-tab") == 2
    assert count(rows, "[Cost] resource-count") == 2
    assert count(rows, "Aggregated") == 2 + 2 + 6 * 3 + 1 + 3 * 2


def test_day2sdk_all_tags(tmp_path):
    tags = dict.fromkeys(
        ("tenant", "assessment", "user", "account", "resource", "health", "project", "security", "organization"),
        True,
    )
    overrides = {"day2sdk": {"tags": tags, "failures_log": ""}}
    env = {"DAY2SDK_ACCESS_KEY_1": "AKIDTEST", "DAY2SDK_SECRET_KEY_1": DAY2_SECRET}
    with mock_api() as (url, hits):
        proc, rows = run_scenario("day2sdk", tmp_path, url, overrides, env=env)
    assert_clean(proc, rows)
    assert ("POST", "/auth/signin") not in hits  # key-pair auth, no sign-in
    assert count(rows, "[Day2SDK] /tenants") == 1
    # Mock returns 2 tenants; every tenant-scoped call runs once per tenant.
    assert count(rows, "[Day2SDK] /tenants/{TenantId}") == 2
    assert count(rows, "[Day2SDK] .../assessments/{AssessmentId}/schedules") == 2
    assert count(rows, "[Day2SDK] /tenants/{TenantId}/accounts/{AccountId}/region-status") == 2
    assert count(rows, "[Day2SDK] /tenants/{TenantId}/security/services/{ServiceId}/summary") == 2
    assert count(rows, "[Day2SDK] /organizations") == 1
    # auth 2 + tenants 1 + categories 1 + per tenant (1 + 9 + 1 + 3 + 4 + 3 + 2 + 5) + orgs 1
    assert count(rows, "Aggregated") == 2 + 1 + 1 + 2 * 28 + 1


def test_mcp_chained_tool_calls(tmp_path):
    # Short-lived steady stage (not the shipped config's 20 rps) so the custom
    # LoadTestShape stops the run itself in a few seconds instead of waiting
    # for run_scenario's 60s --run-time. Duration must cover at least one full
    # 5-step cycle per user (constant_pacing(1.0) -> ~1 call/sec/user).
    mcp_users = 2
    overrides = {"mcp": {"rps_stages": [{"rps": mcp_users, "duration_seconds": 6}]}}
    env = {"MCP_X_API_KEY_1": MCP_KEY, "MCP_AUTHORIZATION_1": MCP_SECRET}
    with mock_api() as (url, hits):
        proc, rows = run_scenario("mcp", tmp_path, url, overrides, env=env)
    assert_clean(proc, rows)
    assert ("POST", "/auth/signin") not in hits  # key-pair auth, no sign-in
    assert ("POST", "/mcp") in hits

    tenants = count(rows, "[MCP] list_tenants")
    assessments = count(rows, "[MCP] list_assessments")
    resources_summary = count(rows, "[MCP] tenant_resources_summary")
    resources_by_type = count(rows, "[MCP] list_resources_by_type")
    health_summary = count(rows, "[MCP] get_health_events_summary")
    # One MCP call per task invocation, cycling list_tenants -> list_assessments
    # -> tenant_resources_summary -> list_resources_by_type ->
    # get_health_events_summary per user; each user's own step sequence never
    # gets more than one call ahead of the next step, so the gap across all
    # mcp_users users combined is bounded by mcp_users. A failure here (rather
    # than just an uneven count) would mean the mock rejected a chained id as
    # unknown -- i.e. the tenant_id threading between calls is broken.
    assert tenants >= 1 and assessments >= 1 and resources_summary >= 1
    assert resources_by_type >= 1 and health_summary >= 1
    assert 0 <= tenants - assessments <= mcp_users
    assert 0 <= assessments - resources_summary <= mcp_users
    assert 0 <= resources_summary - resources_by_type <= mcp_users
    assert 0 <= resources_by_type - health_summary <= mcp_users


def test_journey_home_wafr_health(tmp_path):
    overrides = {
        "wafr": {"think_time_min": 0, "think_time_max": 0},
        "health": {"enabled": True, "mode": "appended"},
        "chat": {"enabled": False},
    }
    with mock_api() as (url, _hits):
        proc, rows = run_scenario("journey", tmp_path, url, overrides)
    assert_clean(proc, rows)
    assert count(rows, "[Auth] /auth/signin") == 1
    assert count(rows, "[HomePage] /subscription/product-catalog") == 3
    assert count(rows, "[HomePage] /org/organization/{id}") == 1
    assert count(rows, "[WAFR] /war-assessment/workload/{id}/findings-summary-by-severity (pillar=security)") == 2
    assert count(rows, "[WAFR] /war-assessment/workload/{id}/findings") == 3
    assert count(rows, "[Health] /health/api/v1/events/{id}/affected-resources") == 1
    # auth 2 + home (1+2+15+2+7) + wafr (1+28+3+5) + health (1+2+1+1+1+1+2)
    assert count(rows, "Aggregated") == 2 + 27 + 37 + 9


def test_journey_health_standalone_skips_home_and_wafr(tmp_path):
    overrides = {"health": {"enabled": True, "mode": "standalone"}, "chat": {"enabled": False}}
    with mock_api() as (url, _hits):
        proc, rows = run_scenario("journey", tmp_path, url, overrides)
    assert_clean(proc, rows)
    assert not any(name.startswith(("[HomePage]", "[WAFR]")) for name in rows)
    assert count(rows, "Aggregated") == 2 + 9
