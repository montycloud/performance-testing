"""Inventory page — Resource Drilldown (VPC -> CFN -> Tags).

Journey per iteration (derived from HAR analysis of a real user clicking
through the Inventory page's resource-type drilldown tabs, ported from the
old-style MCPLAT-37313 `resource_drilldown_locustfile.py`):

  VPC group (parallel): resources_paginated(ResourceType=Vpc)
                         + resources(ResourceType=batch_a_org_resource_type)
  -> batch think
  CFN group (parallel): resources_paginated(ResourceType=Cfn)
                         + resources(ResourceType=batch_a_org_resource_type)
  -> batch think
  Tags group (parallel, all POST): 2x resourcetags + 2x resourcetags_count

Each group's calls fire in parallel; the three groups run strictly
sequentially, matching the originally captured traffic exactly.

/org/resourcetags and /org/resourcetags_count use POST only because their
filter payload doesn't fit a URL query string — server-side both dispatch to
a read-only "getTagList" DB query, same as every GET call above (no writes).
The two near-identical payloads per tag endpoint are both fired intentionally,
replicating the real duplicate-call pattern observed in the HAR rather than
deduping it.

Unlike MSP Ops' export POSTs (confirmed via curl to require "Bearer <token>"),
these two endpoints use the framework's normal raw-token auth header — same as
every GET call — per the original branch's common.py, hence call_post(...,
bearer=False) below.

Request names are prefixed [Inventory] (same page/domain as mcperf/api/inventory.py)
so the report groups them into the existing Inventory section — no
mcperf/reporting/locust_report.py changes needed.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from mcperf.core.config import ScenarioConfig, require_section
from mcperf.locust.base_user import MontyCloudUser

P = "[Inventory]"


@dataclass(frozen=True)
class ResourceDrilldownConfig(ScenarioConfig):
    cloud_provider: str = "AWS"
    # ResourceType sent on the /org/resources call fired alongside each
    # VPC/CFN resources_paginated call — fixed at "CustomerAccount" per the
    # originally captured HAR (same shape as inventory.py's Batch A).
    batch_a_org_resource_type: str = "CustomerAccount"

    @classmethod
    def load_file(cls, path: Path) -> ResourceDrilldownConfig:
        kwargs = cls.base_kwargs(path)
        section = require_section(kwargs["raw"], "resource_drilldown", kwargs["path"])
        return cls(
            **kwargs,
            cloud_provider=str(section.get("cloud_provider", "AWS")),
            batch_a_org_resource_type=str(section.get("batch_a_org_resource_type", "CustomerAccount")),
        )


class ResourceDrilldownUser(MontyCloudUser):
    cfg: ResourceDrilldownConfig | None = None
    log = logging.getLogger("perf_test.resource_drilldown")

    def run_flow(self) -> None:
        self._drilldown_group("Vpc")
        self.batch_think()
        self._drilldown_group("Cfn")
        self.batch_think()
        self.run_batch(self._tags_calls())

    def _drilldown_group(self, resource_type: str) -> None:
        """One VPC/CFN tab: resources_paginated(resource_type) + resources
        (batch_a_org_resource_type), parallel."""
        cfg = self.cfg
        self.run_batch([
            self.call(
                "/org/resources_paginated",
                f"{P} resources_paginated ({resource_type})",
                {
                    "Filters": json.dumps({"Orgs": [self.org_id], "ResourceType": resource_type}),
                    "CloudProvider": cfg.cloud_provider,
                    "Offset": 0,
                    "Limit": 20,
                },
            ),
            self.call(
                "/org/resources",
                f"{P} resources",
                {
                    "CloudProvider": cfg.cloud_provider,
                    "Filters": json.dumps({
                        "Orgs": [self.org_id],
                        "Detail": True,
                        "ResourceType": cfg.batch_a_org_resource_type,
                    }),
                },
            ),
        ])

    def _tags_calls(self) -> list:
        """Tags tab: 2x resourcetags + 2x resourcetags_count, parallel — matching
        the real duplicate-call pattern observed in the HAR (two slightly
        different payloads per endpoint, fired together)."""
        org = self.org_id
        return [
            self.call_post(
                "/org/resourcetags", f"{P} resourcetags",
                {
                    "Orgs": [org], "Operation": "getTagList",
                    "PageSize": 10, "PageOffset": 0, "TagKeys": [], "Keyword": "",
                },
                bearer=False,
            ),
            self.call_post(
                "/org/resourcetags_count", f"{P} resourcetags_count",
                {"Orgs": [org], "Operation": "getTagList"},
                bearer=False,
            ),
            self.call_post(
                "/org/resourcetags", f"{P} resourcetags",
                {"Orgs": [org], "Operation": "getTagList", "PageSize": 10, "PageOffset": 0},
                bearer=False,
            ),
            self.call_post(
                "/org/resourcetags_count", f"{P} resourcetags_count",
                {"Orgs": [org], "Operation": "getTagList", "TagKeys": [], "Keyword": ""},
                bearer=False,
            ),
        ]
