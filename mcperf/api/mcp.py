"""MCP tools/call performance test — Day2SDK via the MCP protocol.

Each task invocation is exactly ONE MCP call (not a full chain), so pacing
with wait_time=constant_pacing(1.0) gives ~1 call/sec per simulated user, and
the simulated user count (driven by McpShape, see mcperf.locust.rps_shape)
approximates the target aggregate calls/sec. "RPS" here means raw MCP call
throughput, not full chains/sec: a 3-call chain spread across 3 task
invocations contributes 3 to the aggregate rate, not 1.

Per-user journey (round-robin state machine, 5 calls per full cycle):
  1. list_tenants                      -> pick a random tenant id
  2. list_assessments(tenant_id)       -> pick a random assessment id
  3. tenant_resources_summary(tenant_id, summary_type, region_codes)
  4. list_resources_by_type(tenant_id, resource_type, page_size, page_number)
  5. get_health_events_summary(tenant_id, summary_type)
  then repeat from 1. with a freshly-picked random tenant.

list_findings is DISABLED (commented out below, step kept for reference) --
re-enable by uncommenting _list_findings_step and its dispatch branch in
run_flow.

If a step's call fails or returns no items, the user logs and retries (stays
on, or falls back to, the step that needs a fresh id) on its next pacing tick
instead of advancing with a stale/missing id.

Authentication is a static x_api_key/Authorization pair per simulated user
(MCP_X_API_KEY_<N> / MCP_AUTHORIZATION_<N> in .env, see .env.example) --
named after the actual HTTP header names (not Day2SDK's AccessKey/SecretKey
wording), sent as `x-api-key` / `authorization` headers on every call.

Request names are prefixed [MCP].
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from locust import constant_pacing

from mcperf.core.config import ScenarioConfig, require_section
from mcperf.core.credentials import load_env_credentials
from mcperf.locust.base_user import MontyCloudUser
from mcperf.locust.http import raw_header_post_jsonrpc
from mcperf.locust.rps_shape import RpsStage, build_rps_shape, parse_rps_stages

API = "/mcp"
CREDENTIAL_PREFIX = "MCP"
CREDENTIAL_KEY_NAMES = ("X_API_KEY", "AUTHORIZATION")
CREDENTIAL_FIELD_NAMES = ("x_api_key", "Authorization")


@dataclass(frozen=True)
class McpConfig(ScenarioConfig):
    tenants_page_size: int = 10
    assessments_page_size: int = 10
    findings_page_size: int = 10  # unused while list_findings is disabled (see module docstring)
    resources_region_codes: tuple[str, ...] = ("us-east-1",)
    resources_summary_type: str = "By-Region"
    resource_type: str = "IAM_ROLE"
    resources_page_size: int = 5
    resources_page_number: int = 1
    health_summary_type: str = "EVENTS_SUMMARY"
    rps_stages: tuple[RpsStage, ...] = (RpsStage(rps=1, duration_seconds=None),)
    ramp_spawn_rate: float = 10.0

    @classmethod
    def load_file(cls, path: Path) -> McpConfig:
        kwargs = cls.base_kwargs(path)
        section = require_section(kwargs["raw"], "mcp", kwargs["path"])
        return cls(
            **kwargs,
            tenants_page_size=int(section.get("tenants_page_size", 10)),
            assessments_page_size=int(section.get("assessments_page_size", 10)),
            findings_page_size=int(section.get("findings_page_size", 10)),
            resources_region_codes=tuple(section.get("resources_region_codes") or ("us-east-1",)),
            resources_summary_type=str(section.get("resources_summary_type", "By-Region")),
            resource_type=str(section.get("resource_type", "IAM_ROLE")),
            resources_page_size=int(section.get("resources_page_size", 5)),
            resources_page_number=int(section.get("resources_page_number", 1)),
            health_summary_type=str(section.get("health_summary_type", "EVENTS_SUMMARY")),
            rps_stages=parse_rps_stages(section.get("rps_stages")),
            ramp_spawn_rate=float(section.get("ramp_spawn_rate", 10.0)),
        )


class McpUser(MontyCloudUser):
    cfg: McpConfig | None = None
    log = logging.getLogger("perf_test.mcp")
    think_before_flow = False
    wait_time = constant_pacing(1.0)

    @classmethod
    def load_credentials(cls, cfg: ScenarioConfig) -> list[dict[str, str]]:
        return load_env_credentials(CREDENTIAL_PREFIX, CREDENTIAL_KEY_NAMES, CREDENTIAL_FIELD_NAMES)

    def authenticate(self) -> bool:
        self.headers = {"x-api-key": self.creds["x_api_key"], "authorization": self.creds["Authorization"]}
        return True

    @property
    def label(self) -> str:
        return f"{self.creds.get('x_api_key', '')[:4]}…"

    def on_start(self) -> None:
        super().on_start()
        self._step = 0
        self._tenant_id: str | None = None
        self._assessment_id: str | None = None
        self._request_id = 0

    def tool_call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self._request_id += 1
        return raw_header_post_jsonrpc(
            self.client, self.headers, API, tool_name, arguments,
            f"[MCP] {tool_name}", self.cfg.api.timeout, self._request_id, self.log,
        )

    # ------------------------------------------------------------------
    # Journey: one MCP call per task invocation (see module docstring)
    # ------------------------------------------------------------------

    def run_flow(self) -> None:
        if self._step == 0:
            self._list_tenants_step()
        elif self._step == 1:
            self._list_assessments_step()
        # elif self._step == 2:
        #     self._list_findings_step()  # DISABLED -- see module docstring
        elif self._step == 2:
            self._tenant_resources_summary_step()
        elif self._step == 3:
            self._list_resources_by_type_step()
        else:
            self._get_health_events_summary_step()

    def _list_tenants_step(self) -> None:
        body = self.tool_call("list_tenants", {"page_size": self.cfg.tenants_page_size})
        tenants = body.get("tenants") or []
        if not tenants:
            self.log.warning("[%s] list_tenants returned no tenants — retrying.", self.label)
            return
        tenant_id = random.choice(tenants).get("id")
        if not tenant_id:
            self.log.warning("[%s] list_tenants returned a tenant with no 'id' — retrying.", self.label)
            return
        self._tenant_id = tenant_id
        self._step = 1

    def _list_assessments_step(self) -> None:
        body = self.tool_call(
            "list_assessments",
            {"tenant_id": self._tenant_id, "page_size": self.cfg.assessments_page_size},
        )
        assessments = body.get("assessments") or []
        if not assessments:
            self.log.info(
                "[%s] tenant %s has no assessments — picking a new tenant.", self.label, self._tenant_id,
            )
            self._step = 0
            return
        assessment_id = random.choice(assessments).get("id")
        if not assessment_id:
            self.log.warning(
                "[%s] list_assessments returned an assessment with no 'id' — retrying.", self.label,
            )
            return
        self._assessment_id = assessment_id
        self._step = 2

    # DISABLED -- see module docstring. Uncomment this method and its
    # dispatch branch in run_flow to re-enable.
    # def _list_findings_step(self) -> None:
    #     self.tool_call(
    #         "list_findings",
    #         {
    #             "tenant_id": self._tenant_id,
    #             "assessment_id": self._assessment_id,
    #             "page_size": self.cfg.findings_page_size,
    #         },
    #     )
    #     self._step = 0  # cycle: pick a fresh random tenant next

    def _tenant_resources_summary_step(self) -> None:
        self.tool_call(
            "tenant_resources_summary",
            {
                "tenant_id": self._tenant_id,
                "summary_type": self.cfg.resources_summary_type,
                "region_codes": list(self.cfg.resources_region_codes),
            },
        )
        self._step = 3

    def _list_resources_by_type_step(self) -> None:
        self.tool_call(
            "list_resources_by_type",
            {
                "tenant_id": self._tenant_id,
                "resource_type": self.cfg.resource_type,
                "page_size": self.cfg.resources_page_size,
                "page_number": self.cfg.resources_page_number,
            },
        )
        self._step = 4

    def _get_health_events_summary_step(self) -> None:
        self.tool_call(
            "get_health_events_summary",
            {"tenant_id": self._tenant_id, "summary_type": self.cfg.health_summary_type},
        )
        self._step = 0  # cycle: pick a fresh random tenant next


McpShape = build_rps_shape(
    lambda: McpUser.cfg.rps_stages if McpUser.cfg else None,
    lambda: McpUser.cfg.ramp_spawn_rate if McpUser.cfg else 10.0,
)
