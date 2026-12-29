"""MSP Ops dashboard — Customer Overview, Tenant List, Account List, Tenant Detail.

Journey per iteration (derived from 2 stg1 + 3 dev1 HAR captures — the dev1
captures, 2026-12-02/03, show the Overview page has grown richer widgets since
the original stg1 captures; batches below reflect the current product):

  Batch 1  Customer Overview bootstrap (parallel) — overview, accounts/summary,
           a sorted/paginated accounts fetch, 3 "recently onboarded" widgets,
           a sorted/paginated aggregated/tenants fetch, tenants/filter-options,
           accounts/filter-options, 3 account-type breakdown widgets, and a
           permissions-breakdown widget (one call per configured value — fires
           one call per DISTINCT permission value actually present in the org;
           confirmed via a 3-permission-tier org firing Basic/Advanced/AuditRole
           all 3 in parallel, same model as the account-type breakdown widget).
           aggregated/tenants' response is captured so Batch 7 can pick a
           tenant_id from it; accounts'/tenants' responses are captured for
           the optional Batch 1b full-dataset sweep.
  Batch 1b (opt-in, disabled by default) Full dataset sweep — the Overview
           page auto-fetches every remaining page of accounts/aggregated-tenants
           in the background once total_count is known. Seen in 2/2 recent dev1
           captures but multiplies request volume with org size, so it stays
           behind msp_ops.overview_full_scan.enabled until explicitly wanted.
  Batch 2  Tenant List landing (default "aggregated" tab, plain limit=
           pagination_limit fetch, confirmed via dev-mspops6.har — NOT reused
           from Batch 1's sorted/limit=overview_limit fetch), then view switch:
           one call per configured view (by_cloud, aws, azure), sequential
           with think time (user clicking tabs). aws/azure views also fire a
           paired tenants/filter-options?cloud_provider=<view> call first
           (confirmed 3/3 dev1 captures); by_cloud does not.
  Batch 3  Account List bootstrap — customer/accounts for the first configured
           status alone (confirmed via 2 real HAR captures that the landing
           tab does NOT re-fetch the base accounts/filter-options call — it's
           already cached from Batch 1).
  Batch 4  Account List — status tabs: one call per remaining configured
           status, sequential with think time (user clicking status tabs).
  Batch 5  Account List — summary: one call per configured status (parallel).
  Batch 6  Account List — provider filter switch: one call per configured
           cloud provider, each paired with accounts/filter-options?cloud_provider=X
           (confirmed 3/3 dev1 captures) for the first status, then the
           remaining statuses one at a time with think time between.
  Batch 7  Tenant Detail — tenants/{id}/overview, then (probabilistically,
           only seen in some HAR captures) tenants/{id}/accounts.
  Batch 8  Export (last batch, enabled by default) — POST .../tenants/export
           and .../accounts/export per configured view, triggering an async
           export. Body shape {"export_format": ..., "filters": [...]}
           confirmed via a direct curl test against
           .../customer/aggregated/tenants/export (2026-12-03); the
           accounts/export endpoint and the by_cloud/aws/azure views are
           assumed symmetric by inference, not independently confirmed.
           Each iteration triggers a REAL async export job in the target org.

Request names are prefixed [MSPOps]; the report groups them into one section.
"""

from __future__ import annotations

import json
import logging
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcperf.core.config import ScenarioConfig, require_section
from mcperf.locust.base_user import MontyCloudUser

P = "[MSPOps]"

DEFAULT_VIEWS = ("by_cloud", "aws", "azure")
DEFAULT_PROVIDERS = ("aws", "azure")
# Account List status tabs. The first entry is the one paired with the
# bootstrap filter-options call (Batch 3/6); the rest are sequential tab
# switches (Batch 4). Confirmed in dev-mspops1.har.
DEFAULT_ACCOUNT_STATUSES = ("connected", "pending", "connection_errors", "action_required")
# "Recently onboarded" Overview widgets — confirmed to exclude "pending".
DEFAULT_ONBOARDED_STATUSES = ("connected", "connection_errors", "action_required")
DEFAULT_ACCOUNT_TYPES = ("MANAGEMENT", "MEMBER", "STANDALONE")
# Permissions-breakdown widget — fires one call per DISTINCT permission value
# actually present in the org (confirmed via a 3-permission-tier org firing
# all 3 values in parallel), same model as DEFAULT_ACCOUNT_TYPES above.
DEFAULT_PERMISSIONS_BREAKDOWN = ("Basic", "Advanced", "AuditRole")
TENANT_SELECTIONS = ("random", "root", "child")
DEFAULT_EXPORT_VIEWS = ("aggregated", "by_cloud", "aws", "azure")
# Confirmed via a direct curl test against dev-api.montycloud.com
# (.../customer/aggregated/tenants/export), 2026-12-03 — "XLS", not "XLSX".
DEFAULT_EXPORT_FORMATS = ("XLS",)
DEFAULT_EXPORT_FILTERS: tuple[dict[str, Any], ...] = ()


def _month_start_iso() -> str:
    """First day of the current month at 00:00:00.000Z.

    Matches the Overview page's "recently onboarded" widget filter value,
    confirmed in dev1 HAR captures (e.g. "2026-12-01T00:00:00.000Z" captured
    during December).
    """
    start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _filter_param(field: str, op: str, values: list[str]) -> str:
    """JSON-encode a single `filters` query param value, e.g. customer/accounts'
    `filters=[{"field":...,"op":...,"value":[...]}]` — must be pre-serialized
    since `requests` can't urlencode a list/dict param value itself."""
    return json.dumps([{"field": field, "op": op, "value": values}])


@dataclass(frozen=True)
class MspOpsConfig(ScenarioConfig):
    pagination_limit: int = 10
    # Account List status tabs cycled in Batches 3/4/5/6 (first entry is paired
    # with the bootstrap filter-options call; the rest are sequential tab switches).
    account_statuses: tuple[str, ...] = DEFAULT_ACCOUNT_STATUSES
    status_think_time_min: float = 1.0
    status_think_time_max: float = 2.0
    views: tuple[str, ...] = DEFAULT_VIEWS
    providers: tuple[str, ...] = DEFAULT_PROVIDERS
    view_think_time_min: float = 1.0
    view_think_time_max: float = 3.0
    provider_think_time_min: float = 1.0
    provider_think_time_max: float = 3.0
    # Which tenant Batch 7 drills into: "random" (any tenant), "root" (the MSP
    # tenant itself, parent_tenant_id == ""), or "child" (a managed tenant).
    tenant_selection: str = "random"
    tenant_detail_think_time_min: float = 1.0
    tenant_detail_think_time_max: float = 2.0
    # Probability Batch 7 also opens the tenant's Accounts tab (tenants/{id}/accounts).
    # Only some HAR captures showed this call — model it as optional.
    accounts_tab_visit_pct: float = 0.5

    # Batch 1 (Overview bootstrap) widgets — confirmed in dev1 HAR captures.
    overview_limit: int = 100
    overview_sort_by: str = "current_month_spend"
    overview_sort_order: str = "desc"
    onboarded_statuses: tuple[str, ...] = DEFAULT_ONBOARDED_STATUSES
    # Account-type breakdown widgets only ever seen for this one cloud provider
    # in both dev1 captures — unconfirmed whether other providers also fire one.
    account_type_provider: str = "aws"
    account_type_breakdown: tuple[str, ...] = DEFAULT_ACCOUNT_TYPES
    # Permissions-breakdown widget — see DEFAULT_PERMISSIONS_BREAKDOWN comment above.
    permissions_breakdown: tuple[str, ...] = DEFAULT_PERMISSIONS_BREAKDOWN

    # Batch 1b (opt-in, full dataset sweep). Disabled by default — replicates
    # the Overview page auto-paginating the entire accounts/tenants dataset in
    # the background, which multiplies request volume with org size (a dev1
    # org with 1200+ accounts fires 12+ extra parallel GETs per iteration).
    overview_full_scan_enabled: bool = False

    # Batch 8 (Export). Disabled by default — the request body schema is
    # unconfirmed (no HAR capture of this call exists). Enable once verified.
    export_enabled: bool = False
    export_views: tuple[str, ...] = DEFAULT_EXPORT_VIEWS
    export_formats: tuple[str, ...] = DEFAULT_EXPORT_FORMATS
    # Optional filters applied to every export call's body, same shape as a
    # single `filters` query-param entry elsewhere ({"field","op","value"}) —
    # confirmed via curl for aggregated/tenants/export (e.g. tenant_name
    # contains / current_month_spend between). Empty by default (export
    # everything, no filtering) since the field set is unconfirmed for the
    # other views/accounts/export.
    export_filters: tuple[dict[str, Any], ...] = DEFAULT_EXPORT_FILTERS
    export_think_time_min: float = 1.0
    export_think_time_max: float = 2.0

    @classmethod
    def load_file(cls, path: Path) -> MspOpsConfig:
        kwargs = cls.base_kwargs(path)
        section = require_section(kwargs["raw"], "msp_ops", kwargs["path"])
        tenant_selection = str(section.get("tenant_selection", "random")).strip().lower()
        if tenant_selection not in TENANT_SELECTIONS:
            raise ValueError(
                f"{kwargs['path']}: msp_ops.tenant_selection must be one of "
                f"{TENANT_SELECTIONS}, got {tenant_selection!r}."
            )
        export_section = section.get("export") or {}
        full_scan_section = section.get("overview_full_scan") or {}
        return cls(
            **kwargs,
            pagination_limit=int(section.get("pagination_limit", 10)),
            account_statuses=tuple(section.get("account_statuses") or DEFAULT_ACCOUNT_STATUSES),
            status_think_time_min=float(section.get("status_think_time_min", 1)),
            status_think_time_max=float(section.get("status_think_time_max", 2)),
            views=tuple(section.get("views") or DEFAULT_VIEWS),
            providers=tuple(section.get("providers") or DEFAULT_PROVIDERS),
            view_think_time_min=float(section.get("view_think_time_min", 1)),
            view_think_time_max=float(section.get("view_think_time_max", 3)),
            provider_think_time_min=float(section.get("provider_think_time_min", 1)),
            provider_think_time_max=float(section.get("provider_think_time_max", 3)),
            tenant_selection=tenant_selection,
            tenant_detail_think_time_min=float(section.get("tenant_detail_think_time_min", 1)),
            tenant_detail_think_time_max=float(section.get("tenant_detail_think_time_max", 2)),
            accounts_tab_visit_pct=float(section.get("accounts_tab_visit_pct", 0.5)),
            overview_limit=int(section.get("overview_limit", 100)),
            overview_sort_by=str(section.get("overview_sort_by", "current_month_spend")),
            overview_sort_order=str(section.get("overview_sort_order", "desc")),
            onboarded_statuses=tuple(section.get("onboarded_statuses") or DEFAULT_ONBOARDED_STATUSES),
            account_type_provider=str(section.get("account_type_provider", "aws")),
            account_type_breakdown=tuple(section.get("account_type_breakdown") or DEFAULT_ACCOUNT_TYPES),
            permissions_breakdown=tuple(section.get("permissions_breakdown") or DEFAULT_PERMISSIONS_BREAKDOWN),
            overview_full_scan_enabled=bool(full_scan_section.get("enabled", False)),
            export_enabled=bool(export_section.get("enabled", False)),
            export_views=tuple(export_section.get("views") or DEFAULT_EXPORT_VIEWS),
            export_formats=tuple(export_section.get("formats") or DEFAULT_EXPORT_FORMATS),
            export_filters=tuple(export_section.get("filters") or DEFAULT_EXPORT_FILTERS),
            export_think_time_min=float(export_section.get("think_time_min", 1)),
            export_think_time_max=float(export_section.get("think_time_max", 2)),
        )


class MspOpsUser(MontyCloudUser):
    cfg: MspOpsConfig | None = None
    log = logging.getLogger("perf_test.msp_ops")

    def run_flow(self) -> None:
        cfg = self.cfg
        statuses = cfg.account_statuses
        primary_status, other_statuses = statuses[0], statuses[1:]

        # Batch 1 — Customer Overview bootstrap. aggregated/tenants and the
        # sorted accounts fetch are wrapped in closures (instead of self.call)
        # so their responses can be read back after the batch — aggregated/tenants
        # for Batch 7's tenant_id pick, both for the optional Batch 1b full scan —
        # while still firing in parallel with everything else.
        captured: dict[str, Any] = {}

        def _aggregated_tenants() -> None:
            captured["tenants"] = self.api_get(
                "/analytics/api/v1/customer/aggregated/tenants", f"{P} customer/aggregated/tenants",
                {
                    "limit": cfg.overview_limit, "offset": 0,
                    "sort_by": cfg.overview_sort_by, "sort_order": cfg.overview_sort_order,
                },
            )

        def _accounts_sorted() -> None:
            captured["accounts"] = self.api_get(
                "/analytics/api/v1/customer/accounts", f"{P} customer/accounts (status=connected, sorted)",
                {
                    "status": "connected", "limit": cfg.overview_limit, "offset": 0,
                    "sort_by": cfg.overview_sort_by, "sort_order": cfg.overview_sort_order,
                },
            )

        onboarded_filter = _filter_param("onboarded_date", "gte", [_month_start_iso()])

        self.run_batch([
            self.call("/analytics/api/v1/customer/overview", f"{P} customer/overview"),
            self.call(
                "/analytics/api/v1/customer/accounts/summary", f"{P} customer/accounts/summary (status=connected)",
                {"status": "connected"},
            ),
            _accounts_sorted,
            *[
                self.call(
                    "/analytics/api/v1/customer/accounts", f"{P} customer/accounts (onboarded, status={status})",
                    {"status": status, "limit": 4, "offset": 0, "filters": onboarded_filter},
                )
                for status in cfg.onboarded_statuses
            ],
            _aggregated_tenants,
            self.call("/analytics/api/v1/customer/tenants/filter-options", f"{P} customer/tenants/filter-options"),
            self.call("/analytics/api/v1/customer/accounts/filter-options", f"{P} customer/accounts/filter-options"),
            *[
                self.call(
                    "/analytics/api/v1/customer/accounts",
                    f"{P} customer/accounts (type={account_type}, cloud_provider={cfg.account_type_provider})",
                    {
                        "status": "connected", "limit": 1, "offset": 0,
                        "cloud_provider": cfg.account_type_provider,
                        "filters": _filter_param("account_type", "in", [account_type]),
                    },
                )
                for account_type in cfg.account_type_breakdown
            ],
            *[
                self.call(
                    "/analytics/api/v1/customer/accounts",
                    f"{P} customer/accounts (permissions={permission})",
                    {
                        "status": "connected", "limit": 1, "offset": 0,
                        "filters": _filter_param("permissions", "in", [permission]),
                    },
                )
                for permission in cfg.permissions_breakdown
            ],
        ])
        self.batch_think()

        # Batch 1b — optional full dataset sweep (opt-in; see
        # msp_ops.overview_full_scan in config.yaml). Loop bounds come from
        # Batch 1's captured total_count, never hardcoded.
        if cfg.overview_full_scan_enabled:
            accounts_total = int((captured.get("accounts") or {}).get("total_count", 0))
            tenants_total = int((captured.get("tenants") or {}).get("total_count", 0))
            sweep_calls = [
                self.call(
                    "/analytics/api/v1/customer/accounts",
                    f"{P} customer/accounts (status=connected, sorted, page)",
                    {
                        "status": "connected", "limit": cfg.overview_limit, "offset": offset,
                        "sort_by": cfg.overview_sort_by, "sort_order": cfg.overview_sort_order,
                    },
                )
                for offset in range(cfg.overview_limit, accounts_total, cfg.overview_limit)
            ] + [
                self.call(
                    "/analytics/api/v1/customer/aggregated/tenants", f"{P} customer/aggregated/tenants (page)",
                    {
                        "limit": cfg.overview_limit, "offset": offset,
                        "sort_by": cfg.overview_sort_by, "sort_order": cfg.overview_sort_order,
                    },
                )
                for offset in range(cfg.overview_limit, tenants_total, cfg.overview_limit)
            ]
            if sweep_calls:
                self.run_batch(sweep_calls)
                self.batch_think()

        # Batch 2 — Tenant List landing (default "aggregated" tab), then one view
        # switch per configured view (sequential). The landing call is a plain
        # limit=pagination_limit fetch (no sort) — confirmed via dev-mspops6.har
        # that the browser does NOT reuse Batch 1's sorted/limit=overview_limit
        # fetch on page revisit, it re-fetches at the list page's own page size.
        self.run_batch([
            self.call(
                "/analytics/api/v1/customer/aggregated/tenants",
                f"{P} customer/aggregated/tenants (view=aggregated)",
                {"limit": cfg.pagination_limit, "offset": 0},
            ),
        ])
        self.think(cfg.view_think_time_min, cfg.view_think_time_max)

        # aws/azure views also fire a paired filter-options?cloud_provider=X call first.
        for view in cfg.views:
            calls = []
            if view in cfg.providers:
                calls.append(self.call(
                    "/analytics/api/v1/customer/tenants/filter-options",
                    f"{P} customer/tenants/filter-options (cloud_provider={view})",
                    {"cloud_provider": view},
                ))
            calls.append(self.call(
                f"/analytics/api/v1/customer/{view}/tenants", f"{P} customer/{view}/tenants",
                {"limit": cfg.pagination_limit, "offset": 0},
            ))
            self.run_batch(calls)
            self.think(cfg.view_think_time_min, cfg.view_think_time_max)
        self.batch_think()

        # Batch 3 — Account List bootstrap: the first configured status alone.
        # No paired base accounts/filter-options call — confirmed via 2 HAR
        # captures that the Account List landing tab doesn't re-fetch it (it's
        # already cached from Batch 1's base accounts/filter-options call).
        self.run_batch([
            self.call(
                "/analytics/api/v1/customer/accounts", f"{P} customer/accounts (status={primary_status})",
                {"status": primary_status, "limit": cfg.pagination_limit, "offset": 0},
            ),
        ])
        self.batch_think()

        # Batch 4 — Account List status tabs, one per remaining configured status (sequential).
        for status in other_statuses:
            self.run_batch([
                self.call(
                    "/analytics/api/v1/customer/accounts", f"{P} customer/accounts (status={status})",
                    {"status": status, "limit": cfg.pagination_limit, "offset": 0},
                ),
            ])
            self.think(cfg.status_think_time_min, cfg.status_think_time_max)
        self.batch_think()

        # Batch 5 — Account List summary, one call per configured status (parallel).
        self.run_batch([
            self.call(
                "/analytics/api/v1/customer/accounts/summary", f"{P} customer/accounts/summary (status={status})",
                {"status": status},
            )
            for status in statuses
        ])
        self.batch_think()

        # Batch 6 — Account List, one provider filter group per configured provider
        # (sequential): filter-options + first status paired, then remaining
        # statuses one at a time.
        for provider in cfg.providers:
            self.run_batch([
                self.call(
                    "/analytics/api/v1/customer/accounts/filter-options",
                    f"{P} customer/accounts/filter-options (cloud_provider={provider})",
                    {"cloud_provider": provider},
                ),
                self.call(
                    "/analytics/api/v1/customer/accounts",
                    f"{P} customer/accounts (status={primary_status}, cloud_provider={provider})",
                    {
                        "status": primary_status, "limit": cfg.pagination_limit, "offset": 0,
                        "cloud_provider": provider,
                    },
                ),
            ])
            for status in other_statuses:
                self.run_batch([
                    self.call(
                        "/analytics/api/v1/customer/accounts",
                        f"{P} customer/accounts (status={status}, cloud_provider={provider})",
                        {"status": status, "limit": cfg.pagination_limit, "offset": 0, "cloud_provider": provider},
                    ),
                ])
                self.think(cfg.status_think_time_min, cfg.status_think_time_max)
            self.think(cfg.provider_think_time_min, cfg.provider_think_time_max)
        self.batch_think()

        # Batch 7 — Tenant Detail.
        tenant_id = self._pick_tenant_id(captured.get("tenants"))
        if not tenant_id:
            self.log.warning("[%s] No tenants returned; skipping Batch 7 (Tenant Detail).", self.label)
            return
        self.log.debug("[%s] MSPOps tenant_id = %s", self.label, tenant_id)

        self.run_batch([
            self.call(f"/analytics/api/v1/tenants/{tenant_id}/overview", f"{P} tenants/{{id}}/overview"),
        ])

        if random.random() < cfg.accounts_tab_visit_pct:
            self.think(cfg.tenant_detail_think_time_min, cfg.tenant_detail_think_time_max)
            self.run_batch([
                self.call(
                    f"/analytics/api/v1/tenants/{tenant_id}/accounts", f"{P} tenants/{{id}}/accounts",
                    {"status": primary_status, "limit": cfg.pagination_limit, "offset": 0},
                ),
            ])

        # Batch 8 — Export (last batch; enabled by default — see msp_ops.export
        # in config.yaml). Body shape {"export_format": ..., "filters": [...]}
        # confirmed via curl against .../customer/aggregated/tenants/export;
        # accounts/export and the by_cloud/aws/azure views assumed symmetric
        # (not independently confirmed).
        if not cfg.export_enabled:
            return
        self.batch_think()
        export_filters = list(cfg.export_filters)
        for view in cfg.export_views:
            for fmt in cfg.export_formats:
                export_body = {"export_format": fmt, "filters": export_filters}
                self.run_batch([
                    self.call_post(
                        f"/analytics/api/v1/customer/{view}/tenants/export",
                        f"{P} customer/{view}/tenants/export (format={fmt})",
                        export_body,
                    ),
                    self.call_post(
                        f"/analytics/api/v1/customer/{view}/accounts/export",
                        f"{P} customer/{view}/accounts/export (format={fmt})",
                        export_body,
                    ),
                ])
                self.think(cfg.export_think_time_min, cfg.export_think_time_max)

    def _pick_tenant_id(self, tenants_response: dict[str, Any] | None) -> str:
        rows = (tenants_response or {}).get("rows") or []
        if not rows:
            return ""
        if self.cfg.tenant_selection == "root":
            candidates = [r for r in rows if not r.get("parent_tenant_id")] or rows
        elif self.cfg.tenant_selection == "child":
            candidates = [r for r in rows if r.get("parent_tenant_id")] or rows
        else:
            candidates = rows
        return str(random.choice(candidates).get("tenant_id", ""))
