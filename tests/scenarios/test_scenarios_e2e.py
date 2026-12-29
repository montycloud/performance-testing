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


def test_resource_drilldown(tmp_path):
    with mock_api() as (url, hits):
        proc, rows = run_scenario("resource_drilldown", tmp_path, url, {"load": {"iterations": 2}}, users=1)
    assert_clean(proc, rows)
    # 1 user x 2 iterations: VPC + CFN groups each fire resources_paginated once
    # (different ResourceType per group) plus the shared "resources" call.
    assert count(rows, "[Inventory] resources_paginated (Vpc)") == 2
    assert count(rows, "[Inventory] resources_paginated (Cfn)") == 2
    assert count(rows, "[Inventory] resources") == 4  # once per group (VPC + CFN) per iteration
    # Tags group: 2x resourcetags + 2x resourcetags_count per iteration.
    assert count(rows, "[Inventory] resourcetags") == 4
    assert count(rows, "[Inventory] resourcetags_count") == 4
    assert hits[("POST", "/org/resourcetags")] == 4
    assert hits[("POST", "/org/resourcetags_count")] == 4
    reports = list(tmp_path.glob("custom_resource_drilldown_*.html"))
    assert len(reports) == 1
    assert "Inventory" in reports[0].read_text(encoding="utf-8")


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


def test_cost_dashboard_v2(tmp_path):
    overrides = {"cost_dashboard": {
        "preset_think_time_min": 0, "preset_think_time_max": 0,
        "date_range_presets": [{"label": "30d", "days_back": 30}, {"label": "7d", "days_back": 7}],
        "v2": {"enabled": True},
    }}
    with mock_api() as (url, _hits):
        proc, rows = run_scenario("cost_dashboard", tmp_path, url, overrides)
    assert_clean(proc, rows)
    # v1 counts are unchanged from test_cost_dashboard; v2 fires alongside every
    # v1 call that has a counterpart, same cadence (once per batch-1 call, once
    # per pass for batch 2, once per preset for batch 4).
    assert count(rows, "[Cost] cost-dashboard") == 1
    assert count(rows, "[Cost] cost-dashboard (v2)") == 1
    assert count(rows, "[Cost] cost-summary (by-account) (v2)") == 3
    assert count(rows, "[Cost] resource-summary (v2)") == 3
    assert count(rows, "[Cost] spend-trend (v2)") == 3
    assert count(rows, "[Cost] spend-trend-tab (v2)") == 2
    assert count(rows, "[Cost] spend-breakdown-summary (v2)") == 2
    # No v2 counterpart: unaffected.
    assert count(rows, "[Cost] lookup-tag-keys") == 1
    assert count(rows, "[Cost] resource-count") == 2
    # v1-only total (29, see test_cost_dashboard) + v2: batch1 1 + batch2 4*3 + batch4 2*2
    assert count(rows, "Aggregated") == (2 + 2 + 6 * 3 + 1 + 3 * 2) + (1 + 4 * 3 + 2 * 2)
    reports = list(tmp_path.glob("custom_cost_dashboard_*.html"))
    assert len(reports) == 1
    assert "v1 vs v2 Comparison" in reports[0].read_text(encoding="utf-8")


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


def test_msp_ops(tmp_path):
    overrides = {"load": {"iterations": 2}, "msp_ops": {
        "view_think_time_min": 0, "view_think_time_max": 0,
        "status_think_time_min": 0, "status_think_time_max": 0,
        "provider_think_time_min": 0, "provider_think_time_max": 0,
        "tenant_detail_think_time_min": 0, "tenant_detail_think_time_max": 0,
        "accounts_tab_visit_pct": 1.0,
        # Shipped config.yaml now defaults this to true (verified against a
        # large org's HAR) — disable here so this test keeps exercising the
        # no-full-scan path; test_msp_ops_overview_full_scan covers enabled=True.
        "overview_full_scan": {"enabled": False},
        "export": {"think_time_min": 0, "think_time_max": 0},
    }}
    with mock_api() as (url, hits):
        proc, rows = run_scenario("msp_ops", tmp_path, url, overrides, users=1)
    assert_clean(proc, rows)
    # Batch 1 — Overview bootstrap, once per iteration.
    assert count(rows, "[MSPOps] customer/overview") == 2
    assert count(rows, "[MSPOps] customer/accounts/summary (status=connected)") == 2 + 2  # + Batch 5
    assert count(rows, "[MSPOps] customer/accounts (status=connected, sorted)") == 2
    for status in ("connected", "connection_errors", "action_required"):
        assert count(rows, f"[MSPOps] customer/accounts (onboarded, status={status})") == 2
    assert count(rows, "[MSPOps] customer/aggregated/tenants") == 2
    assert count(rows, "[MSPOps] customer/tenants/filter-options") == 2
    for account_type in ("MANAGEMENT", "MEMBER", "STANDALONE"):
        assert count(rows, f"[MSPOps] customer/accounts (type={account_type}, cloud_provider=aws)") == 2
    for permission in ("Basic", "Advanced", "AuditRole"):
        assert count(rows, f"[MSPOps] customer/accounts (permissions={permission})") == 2
    # Batch 1b (full scan) disabled by default: no extra "(page)" rows.
    assert not any("(page)" in name for name in rows)
    # Batch 2 — landing call (plain limit=pagination_limit fetch) + one call
    # per configured view, once per iteration; aws/azure also pair a
    # cloud_provider filter-options call.
    assert count(rows, "[MSPOps] customer/aggregated/tenants (view=aggregated)") == 2
    assert count(rows, "[MSPOps] customer/by_cloud/tenants") == 2
    assert count(rows, "[MSPOps] customer/aws/tenants") == 2
    assert count(rows, "[MSPOps] customer/azure/tenants") == 2
    assert count(rows, "[MSPOps] customer/tenants/filter-options (cloud_provider=aws)") == 2
    assert count(rows, "[MSPOps] customer/tenants/filter-options (cloud_provider=azure)") == 2
    # Batch 3 — accounts bootstrap (first configured status alone; no paired
    # base accounts/filter-options call — confirmed absent from real traffic,
    # it's already cached from Batch 1's base accounts/filter-options call).
    assert count(rows, "[MSPOps] customer/accounts/filter-options") == 2
    assert count(rows, "[MSPOps] customer/accounts (status=connected)") == 2
    # Batch 4 — status tabs for the remaining configured statuses.
    for status in ("pending", "connection_errors", "action_required"):
        assert count(rows, f"[MSPOps] customer/accounts (status={status})") == 2
    # Batch 5 — summary, one call per configured status.
    for status in ("pending", "connection_errors", "action_required"):
        assert count(rows, f"[MSPOps] customer/accounts/summary (status={status})") == 2
    # Batch 6 — one provider group per configured provider.
    for provider in ("aws", "azure"):
        assert count(rows, f"[MSPOps] customer/accounts/filter-options (cloud_provider={provider})") == 2
        assert count(rows, f"[MSPOps] customer/accounts (status=connected, cloud_provider={provider})") == 2
        for status in ("pending", "connection_errors", "action_required"):
            assert count(rows, f"[MSPOps] customer/accounts (status={status}, cloud_provider={provider})") == 2
    # Batch 7 — tenant detail; accounts_tab_visit_pct=1.0 forces the accounts call too.
    assert count(rows, "[MSPOps] tenants/{id}/overview") == 2
    assert count(rows, "[MSPOps] tenants/{id}/accounts") == 2
    # Batch 8 — Export, enabled by default as the final batch; one call per
    # configured view (shipped default: aggregated, by_cloud, aws, azure) x format (XLS).
    for view in ("aggregated", "by_cloud", "aws", "azure"):
        assert count(rows, f"[MSPOps] customer/{view}/tenants/export (format=XLS)") == 2
        assert count(rows, f"[MSPOps] customer/{view}/accounts/export (format=XLS)") == 2
        assert hits[("POST", f"/analytics/api/v1/customer/{view}/tenants/export")] == 2
        assert hits[("POST", f"/analytics/api/v1/customer/{view}/accounts/export")] == 2
    reports = list(tmp_path.glob("custom_msp_ops_*.html"))
    assert len(reports) == 1
    assert "MSP Ops" in reports[0].read_text(encoding="utf-8")


def test_msp_ops_overview_full_scan(tmp_path):
    overrides = {"load": {"iterations": 1}, "msp_ops": {
        "view_think_time_min": 0, "view_think_time_max": 0,
        "status_think_time_min": 0, "status_think_time_max": 0,
        "provider_think_time_min": 0, "provider_think_time_max": 0,
        "tenant_detail_think_time_min": 0, "tenant_detail_think_time_max": 0,
        "batch_think_time_min": 0, "batch_think_time_max": 0,
        "accounts_tab_visit_pct": 0.0,
        "overview_full_scan": {"enabled": True},
        "export": {"enabled": False},
    }}
    with mock_api() as (url, _hits):
        proc, rows = run_scenario("msp_ops", tmp_path, url, overrides, users=1)
    assert_clean(proc, rows)
    # Mock's total_count=250, overview_limit=100 -> offsets 100, 200 (2 extra
    # pages each), count comes from Batch 1's captured response, not hardcoded.
    assert count(rows, "[MSPOps] customer/accounts (status=connected, sorted, page)") == 2
    assert count(rows, "[MSPOps] customer/aggregated/tenants (page)") == 2


def test_msp_ops_export(tmp_path):
    overrides = {"load": {"iterations": 1}, "msp_ops": {
        "view_think_time_min": 0, "view_think_time_max": 0,
        "provider_think_time_min": 0, "provider_think_time_max": 0,
        "tenant_detail_think_time_min": 0, "tenant_detail_think_time_max": 0,
        "batch_think_time_min": 0, "batch_think_time_max": 0,
        "accounts_tab_visit_pct": 0.0,
        "export": {
            "enabled": True, "think_time_min": 0, "think_time_max": 0,
            "views": ["aggregated", "aws"], "formats": ["XLS"],
            "filters": [{"field": "tenant_name", "op": "contains", "value": ["tech"]}],
        },
    }}
    with mock_api() as (url, hits):
        proc, rows = run_scenario("msp_ops", tmp_path, url, overrides, users=1)
    assert_clean(proc, rows)
    for view in ("aggregated", "aws"):
        assert count(rows, f"[MSPOps] customer/{view}/tenants/export (format=XLS)") == 1
        assert count(rows, f"[MSPOps] customer/{view}/accounts/export (format=XLS)") == 1
        assert hits[("POST", f"/analytics/api/v1/customer/{view}/tenants/export")] == 1
        assert hits[("POST", f"/analytics/api/v1/customer/{view}/accounts/export")] == 1
    # by_cloud / azure not in the configured export views: no calls fired.
    assert not any("by_cloud/tenants/export" in name or "azure/tenants/export" in name for name in rows)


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
    assert count(rows, "[HomePage] /subscription/product-catalog") == 1
    assert count(rows, "[HomePage] /org/organization/{id}") == 1
    assert count(rows, "[WAFR] /war-assessment/workload/{id}/findings-summary-by-severity (pillar=security)") == 2
    assert count(rows, "[WAFR] /war-assessment/workload/{id}/findings") == 3
    assert count(rows, "[Health] /health/api/v1/events/{id}/affected-resources") == 1
    # auth 2 + home (1+1+1+8+2+2+7) + wafr (1+28+3+5) + health (1+2+1+1+1+1+2)
    assert count(rows, "Aggregated") == 2 + 22 + 37 + 9


def test_journey_homepage_disabled(tmp_path):
    overrides = {"homepage": {"enabled": False}, "wafr": {"think_time_min": 0, "think_time_max": 0}}
    with mock_api() as (url, _hits):
        proc, rows = run_scenario("journey", tmp_path, url, overrides)
    assert_clean(proc, rows)
    assert not any(name.startswith("[HomePage]") for name in rows)
    assert count(rows, "[WAFR] /war-assessment/workload/{id}/findings") == 3
    # auth 2 + wafr (1+28+3+5); health/chat disabled by the shipped config's defaults.
    assert count(rows, "Aggregated") == 2 + 37


def test_journey_wafr_disabled(tmp_path):
    overrides = {"wafr": {"enabled": False}}
    with mock_api() as (url, _hits):
        proc, rows = run_scenario("journey", tmp_path, url, overrides)
    assert_clean(proc, rows)
    assert not any(name.startswith("[WAFR]") for name in rows)
    assert count(rows, "[HomePage] /org/organization/{id}") == 1
    assert count(rows, "[HomePage] /subscription/product-catalog") == 1
    # auth 2 + home (1+1+1+8+2+2+7); health/chat disabled by the shipped config's defaults.
    assert count(rows, "Aggregated") == 2 + 22


def test_journey_health_standalone_skips_home_and_wafr(tmp_path):
    overrides = {"health": {"enabled": True, "mode": "standalone"}, "chat": {"enabled": False}}
    with mock_api() as (url, _hits):
        proc, rows = run_scenario("journey", tmp_path, url, overrides)
    assert_clean(proc, rows)
    assert not any(name.startswith(("[HomePage]", "[WAFR]")) for name in rows)
    assert count(rows, "Aggregated") == 2 + 9
