"""MSP Ops dashboard — Customer Overview, Tenant List, Account List, Tenant Detail.

Journey per iteration — 7 batches, calls inside a batch fire in parallel,
batches run in order (derived from two independent HAR captures, MSP ops 1 & 2):

  Batch 1  Customer Overview bootstrap — overview + tenants/filter-options +
           aggregated/tenants fire together on page load. aggregated/tenants'
           response is captured so Batch 6 can pick a tenant_id from it.
  Batch 2  Tenant List — view switch: one call per configured view
           (by_cloud, aws, azure), sequential with think time (user clicking tabs).
  Batch 3  Account List bootstrap — accounts/filter-options + accounts(status=connected).
  Batch 4  Account List — summary.
  Batch 5  Account List — provider filter switch: one call per configured
           cloud provider, sequential with think time.
  Batch 6  Tenant Detail — tenants/{id}/overview, then (probabilistically,
           only seen in one of the two HAR captures) tenants/{id}/accounts.
  Batch 7  Export (opt-in, disabled by default) — POST .../tenants/export and
           .../accounts/export per configured view, triggering an async XLSX
           export. Neither HAR capture shows this call (it's made internally,
           not visible on the browser network tab); the endpoint/method were
           confirmed directly, but the request body is a best guess — verify
           and adjust msp_ops.export once a real capture or API spec exists.

Request names are prefixed [MSPOps]; the report groups them into one section.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcperf.core.config import ScenarioConfig, require_section
from mcperf.locust.base_user import MontyCloudUser

P = "[MSPOps]"

DEFAULT_VIEWS = ("by_cloud", "aws", "azure")
DEFAULT_PROVIDERS = ("aws", "azure")
TENANT_SELECTIONS = ("random", "root", "child")
DEFAULT_EXPORT_VIEWS = ("aggregated", "by_cloud", "aws", "azure")
DEFAULT_EXPORT_FORMATS = ("XLSX",)


@dataclass(frozen=True)
class MspOpsConfig(ScenarioConfig):
    pagination_limit: int = 10
    account_status: str = "connected"
    views: tuple[str, ...] = DEFAULT_VIEWS
    providers: tuple[str, ...] = DEFAULT_PROVIDERS
    view_think_time_min: float = 1.0
    view_think_time_max: float = 3.0
    provider_think_time_min: float = 1.0
    provider_think_time_max: float = 3.0
    # Which tenant Batch 6 drills into: "random" (any tenant), "root" (the MSP
    # tenant itself, parent_tenant_id == ""), or "child" (a managed tenant).
    tenant_selection: str = "random"
    tenant_detail_think_time_min: float = 1.0
    tenant_detail_think_time_max: float = 2.0
    # Probability Batch 6 also opens the tenant's Accounts tab (tenants/{id}/accounts).
    # Only one of the two HAR captures showed this call — model it as optional.
    accounts_tab_visit_pct: float = 0.5

    # Batch 7 (Export). Disabled by default — the request body schema is
    # unconfirmed (no HAR capture of this call exists). Enable once verified.
    export_enabled: bool = False
    export_views: tuple[str, ...] = DEFAULT_EXPORT_VIEWS
    export_formats: tuple[str, ...] = DEFAULT_EXPORT_FORMATS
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
        return cls(
            **kwargs,
            pagination_limit=int(section.get("pagination_limit", 10)),
            account_status=str(section.get("account_status", "connected")),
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
            export_enabled=bool(export_section.get("enabled", False)),
            export_views=tuple(export_section.get("views") or DEFAULT_EXPORT_VIEWS),
            export_formats=tuple(export_section.get("formats") or DEFAULT_EXPORT_FORMATS),
            export_think_time_min=float(export_section.get("think_time_min", 1)),
            export_think_time_max=float(export_section.get("think_time_max", 2)),
        )


class MspOpsUser(MontyCloudUser):
    cfg: MspOpsConfig | None = None
    log = logging.getLogger("perf_test.msp_ops")

    def run_flow(self) -> None:
        cfg = self.cfg

        # Batch 1 — Customer Overview bootstrap. The aggregated/tenants call is
        # wrapped in a closure (instead of self.call) so its response can be read
        # back after the batch, while still firing in parallel with the other two.
        captured: dict[str, Any] = {}

        def _aggregated_tenants() -> None:
            captured["tenants"] = self.api_get(
                "/analytics/api/v1/customer/aggregated/tenants", f"{P} customer/aggregated/tenants",
                {"limit": cfg.pagination_limit, "offset": 0},
            )

        self.run_batch([
            self.call("/analytics/api/v1/customer/overview", f"{P} customer/overview"),
            self.call("/analytics/api/v1/customer/tenants/filter-options", f"{P} customer/tenants/filter-options"),
            _aggregated_tenants,
        ])
        self.batch_think()

        # Batch 2 — Tenant List, one view switch per configured view (sequential).
        for view in cfg.views:
            self.run_batch([
                self.call(
                    f"/analytics/api/v1/customer/{view}/tenants", f"{P} customer/{view}/tenants",
                    {"limit": cfg.pagination_limit, "offset": 0},
                ),
            ])
            self.think(cfg.view_think_time_min, cfg.view_think_time_max)
        self.batch_think()

        # Batch 3 — Account List bootstrap.
        self.run_batch([
            self.call("/analytics/api/v1/customer/accounts/filter-options", f"{P} customer/accounts/filter-options"),
            self.call(
                "/analytics/api/v1/customer/accounts", f"{P} customer/accounts (status={cfg.account_status})",
                {"status": cfg.account_status, "limit": cfg.pagination_limit, "offset": 0},
            ),
        ])
        self.batch_think()

        # Batch 4 — Account List summary.
        self.run_batch([
            self.call(
                "/analytics/api/v1/customer/accounts/summary", f"{P} customer/accounts/summary",
                {"status": cfg.account_status},
            ),
        ])
        self.batch_think()

        # Batch 5 — Account List, one provider filter per configured provider (sequential).
        for provider in cfg.providers:
            self.run_batch([
                self.call(
                    "/analytics/api/v1/customer/accounts", f"{P} customer/accounts (cloud_provider={provider})",
                    {
                        "status": cfg.account_status, "limit": cfg.pagination_limit, "offset": 0,
                        "cloud_provider": provider,
                    },
                ),
            ])
            self.think(cfg.provider_think_time_min, cfg.provider_think_time_max)
        self.batch_think()

        # Batch 6 — Tenant Detail.
        tenant_id = self._pick_tenant_id(captured.get("tenants"))
        if not tenant_id:
            self.log.warning("[%s] No tenants returned; skipping Batch 6 (Tenant Detail).", self.label)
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
                    {"status": cfg.account_status, "limit": cfg.pagination_limit, "offset": 0},
                ),
            ])

        # Batch 7 — Export (opt-in; see msp_ops.export in config.yaml).
        if not cfg.export_enabled:
            return
        self.batch_think()
        for view in cfg.export_views:
            for fmt in cfg.export_formats:
                self.run_batch([
                    self.call_post(
                        f"/analytics/api/v1/customer/{view}/tenants/export",
                        f"{P} customer/{view}/tenants/export (format={fmt})",
                        {"Format": fmt},
                    ),
                    self.call_post(
                        f"/analytics/api/v1/customer/{view}/accounts/export",
                        f"{P} customer/{view}/accounts/export (format={fmt})",
                        {"Format": fmt},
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
