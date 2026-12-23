#!/usr/bin/env python3
"""
MontyCloud Inventory — Resource Drilldown (VPC -> CFN -> Tags) Locust Test
=========================================================
Standalone Locust scenario simulating a user clicking through the Inventory
page's resource-type drilldown tabs, derived directly from HAR analysis of
real UI traffic (see the user's shared
`qa-us-app.montycloud.com_resources.har`):

  Sign in -> think time -> VPC group (parallel) -> think time ->
  CFN group (parallel) -> think time -> Tags group (parallel) ->
  loop or stop (see `run_mode` below).

Each group's calls fire in PARALLEL via gevent greenlets (common.run_batch(),
same mechanism inventory_locustfile.py's Batch A/B/C use); the three groups
themselves run strictly SEQUENTIALLY, matching the captured traffic exactly —
no group starts until the previous one's calls have all completed.

VPC group (parallel):
  GET /org/resources_paginated (Filters.ResourceType=Vpc, Offset=0, Limit=20)
  GET /org/resources (Filters.ResourceType=CustomerAccount, Detail=true)

CFN group (parallel):
  GET /org/resources_paginated (Filters.ResourceType=Cfn, Offset=0, Limit=20)
  GET /org/resources (Filters.ResourceType=CustomerAccount, Detail=true)

Tags group (parallel, all POST):
  POST /org/resourcetags        {"Operation":"getTagList","PageSize":10,"PageOffset":0,"TagKeys":[],"Keyword":""}
  POST /org/resourcetags_count  {"Operation":"getTagList"}
  POST /org/resourcetags        {"Operation":"getTagList","PageSize":10,"PageOffset":0}
  POST /org/resourcetags_count  {"Operation":"getTagList","TagKeys":[],"Keyword":""}

/org/resourcetags and /org/resourcetags_count use POST only because their
filter payload doesn't fit a URL query string — server-side both dispatch to
a read-only "getTagList" DB query (get_org_database_session_ro(), SELECT-only,
no writes), same as every GET call above. The two near-identical payloads per
tag endpoint are both fired intentionally (replicating the real duplicate-call
pattern observed in the HAR, not deduping it) — this test replicates actual
observed user/UI behavior, it does not "fix" it.

Request names are prefixed [Inventory] (same domain/page as
inventory_locustfile.py and inventory_endpoint_load_locustfile.py) so
report_generator.py buckets them into its existing "Inventory" report
section — no report_generator.py changes needed.

This file intentionally does NOT import inventory_locustfile.py or
inventory_endpoint_load_locustfile.py — it is fully standalone so it can be
run on its own, exercising only these endpoints, independent of (and without
needing to disable) either of those other two tests.

Usage (headless — recommended):
    locust -f resource_drilldown_locustfile.py --headless \\
      --users 10 --spawn-rate 2 --run-time 5m --env qa \\
      --html reports/resource_drilldown_report.html \\
      --csv reports/resource_drilldown_stats
"""

import json
import logging
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import gevent
from dotenv import load_dotenv
from locust import HttpUser, constant, events, task
from locust.exception import StopUser
from locust.runners import STATE_CLEANUP, STATE_STOPPED, STATE_STOPPING, WorkerRunner
from locust.stats import CSV_STATS_FLUSH_INTERVAL_SEC, CSV_STATS_INTERVAL_SEC

logger = logging.getLogger("perf_test.resource_drilldown")

# ---------------------------------------------------------------------------
# Bootstrap: config + users (shared helpers live in common.py)
# ---------------------------------------------------------------------------

_HERE = Path(__file__).parent
_CONFIG_FILE = _HERE / "config.yaml"
_ENV_FILE = _HERE / ".env"

load_dotenv(dotenv_path=_ENV_FILE, override=False)

if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import common  # noqa: E402

CFG: Dict[str, Any] = common.load_config(_CONFIG_FILE)

_ENVIRONMENTS, _DEFAULT_ENV = common.resolve_environments(
    CFG["api"], "resource_drilldown_locustfile.py"
)
BASE_URL: str = _ENVIRONMENTS[_DEFAULT_ENV]
MC_DEBUG_MODE: bool = bool(CFG["api"].get("mc_debug_mode", True))
TIMEOUT: int = int(CFG["api"].get("timeout_seconds", 40))

# Resource-drilldown flow config (config section: `resource_drilldown`) —
# fully self-contained, does not read inventory:/endpoint_load:'s settings.
_cfg: Dict[str, Any] = CFG.get("resource_drilldown", {}) or {}
if not _cfg:
    raise ValueError(
        "config.yaml has no 'resource_drilldown:' section — see config.yaml "
        "for the expected keys (enabled, cloud_provider, users_csv, ...)."
    )

_users_csv_raw: str = _cfg.get("users_csv", "./users.csv")
_users_csv_path = Path(_users_csv_raw)
if not _users_csv_path.is_absolute():
    _users_csv_path = (_HERE / _users_csv_path).resolve()
USER_COUNT: int = int(_cfg.get("user_count", 1))

_THINK_MIN: float = float(_cfg.get("think_time_min", 2))
_THINK_MAX: float = float(_cfg.get("think_time_max", 5))

# Think time between the VPC, CFN and Tags groups.
_BATCH_THINK_MIN: float = float(_cfg.get("batch_think_time_min", 1))
_BATCH_THINK_MAX: float = float(_cfg.get("batch_think_time_max", 3))

_RUN_MODE: str = str(_cfg.get("run_mode", "continuous")).strip().lower()
_ITERATIONS: int = max(1, int(_cfg.get("iterations", 1)))

USERS: List[Dict[str, str]] = common.load_users(_users_csv_path, USER_COUNT, logger)
_user_claimer = common.UserClaimer(USERS)

_RESOURCE_DRILLDOWN_ENABLED: bool = bool(_cfg.get("enabled", True))
_RESOURCE_DRILLDOWN_MODE: str = str(_cfg.get("mode", "standalone")).strip().lower()
_CLOUD_PROVIDER: str = str(_cfg.get("cloud_provider", "AWS"))
_BATCH_A_ORG_RESOURCE_TYPE: str = str(_cfg.get("batch_a_org_resource_type", "CustomerAccount"))


# ---------------------------------------------------------------------------
# Custom CLI flag: --env <key>
# ---------------------------------------------------------------------------


@events.init_command_line_parser.add_listener
def _add_custom_args(parser) -> None:
    parser.add_argument(
        "--env",
        type=str,
        default=None,
        choices=sorted(_ENVIRONMENTS),
        help=(
            f"Environment to target ({'/'.join(sorted(_ENVIRONMENTS))}). "
            f"Defaults to api.default_env in config.yaml ({_DEFAULT_ENV})."
        ),
    )


# ---------------------------------------------------------------------------
# Locust User class
# ---------------------------------------------------------------------------


class ResourceDrilldownUser(HttpUser):
    """
    Simulates a single MontyCloud user clicking through the Inventory page's
    VPC -> CFN -> Tags resource-type drilldown tabs:
      1. Sign in (on_start — once per spawn).
      2. @task: run the drilldown flow — VPC group (parallel), then CFN
         group (parallel), then Tags group (parallel), each separated by a
         short think time. Loops for the whole run (continuous) or stops
         after `iterations` journeys (single_journey), per config.

    Request names are prefixed [Inventory] so report_generator.py buckets
    them into its existing "Inventory" report section, same convention as
    inventory_locustfile.py / inventory_endpoint_load_locustfile.py.
    """

    wait_time = constant(0)
    host = BASE_URL

    def on_start(self) -> None:
        self._creds: Dict[str, str] = _user_claimer.claim()
        self._token: Optional[str] = None
        self._org_id: str = ""
        self._iterations_done: int = 0

        opts = getattr(self.environment, "parsed_options", None)
        env_choice = (getattr(opts, "env", None) or _DEFAULT_ENV).strip().lower()
        base_url = _ENVIRONMENTS.get(env_choice)
        if not base_url:
            logger.error(
                "Unknown --env %r (expected one of %s); falling back to %r.",
                env_choice, sorted(_ENVIRONMENTS), _DEFAULT_ENV,
            )
            base_url = _ENVIRONMENTS[_DEFAULT_ENV]
        self.client.base_url = base_url

        self._token, self._org_id = common.signin(
            self.client, self._creds, MC_DEBUG_MODE, TIMEOUT, logger,
        )
        if not self._token:
            logger.error(
                "[%s] No token available; removing user from pool.",
                self._creds.get("Email", "unknown"),
            )
            raise StopUser()

    def _get(self, path: str, name: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return common.authenticated_get(
            self.client, self._token, path, name, TIMEOUT, logger, params=params,
        )

    def _post(self, path: str, name: str, json_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return common.authenticated_post(
            self.client, self._token, path, name, json_body, TIMEOUT, logger,
        )

    def _run_batch(self, callables: List) -> None:
        common.run_batch(callables)

    # ------------------------------------------------------------------
    # Main task
    # ------------------------------------------------------------------

    @task
    def drilldown_journey(self) -> None:
        if not self._token:
            self._token, self._org_id = common.signin(
                self.client, self._creds, MC_DEBUG_MODE, TIMEOUT, logger,
            )
            if not self._token:
                logger.error(
                    "[%s] No token available; removing user from pool.",
                    self._creds.get("Email", "unknown"),
                )
                raise StopUser()

        gevent.sleep(random.uniform(_THINK_MIN, _THINK_MAX))
        self._drilldown_flow()

        if _RUN_MODE == "single_journey":
            self._iterations_done += 1
            if self._iterations_done >= _ITERATIONS:
                raise StopUser()
            logger.info(
                "[%s] journey %d/%d complete",
                self._creds.get("Email", "unknown"),
                self._iterations_done, _ITERATIONS,
            )

    # ------------------------------------------------------------------
    # Drilldown flow  (VPC group -> CFN group -> Tags group, sequential;
    # each group's calls fire in parallel)
    # ------------------------------------------------------------------

    def _resources_paginated(self, resource_type: str) -> None:
        self._get(
            "/org/resources_paginated",
            f"[Inventory] resources_paginated ({resource_type})",
            params={
                "Filters": json.dumps({"Orgs": [self._org_id], "ResourceType": resource_type}),
                "CloudProvider": _CLOUD_PROVIDER,
                "Offset": 0,
                "Limit": 20,
            },
        )

    def _resources(self) -> None:
        self._get(
            "/org/resources",
            "[Inventory] resources",
            params={
                "CloudProvider": _CLOUD_PROVIDER,
                "Filters": json.dumps({
                    "Orgs": [self._org_id],
                    "Detail": True,
                    "ResourceType": _BATCH_A_ORG_RESOURCE_TYPE,
                }),
            },
        )

    def _resourcetags(self, page_size: Optional[int] = None, page_offset: Optional[int] = None,
                       tag_keys: Optional[List[str]] = None, keyword: Optional[str] = None) -> None:
        body: Dict[str, Any] = {"Orgs": [self._org_id], "Operation": "getTagList"}
        if page_size is not None:
            body["PageSize"] = page_size
        if page_offset is not None:
            body["PageOffset"] = page_offset
        if tag_keys is not None:
            body["TagKeys"] = tag_keys
        if keyword is not None:
            body["Keyword"] = keyword
        self._post("/org/resourcetags", "[Inventory] resourcetags", json_body=body)

    def _resourcetags_count(self, tag_keys: Optional[List[str]] = None, keyword: Optional[str] = None) -> None:
        body: Dict[str, Any] = {"Orgs": [self._org_id], "Operation": "getTagList"}
        if tag_keys is not None:
            body["TagKeys"] = tag_keys
        if keyword is not None:
            body["Keyword"] = keyword
        self._post("/org/resourcetags_count", "[Inventory] resourcetags_count", json_body=body)

    def _group_vpc(self) -> None:
        """VPC tab: resources_paginated(Vpc) + resources(CustomerAccount), parallel."""
        self._run_batch([
            lambda: self._resources_paginated("Vpc"),
            self._resources,
        ])
        gevent.sleep(random.uniform(_BATCH_THINK_MIN, _BATCH_THINK_MAX))

    def _group_cfn(self) -> None:
        """CFN tab: resources_paginated(Cfn) + resources(CustomerAccount), parallel."""
        self._run_batch([
            lambda: self._resources_paginated("Cfn"),
            self._resources,
        ])
        gevent.sleep(random.uniform(_BATCH_THINK_MIN, _BATCH_THINK_MAX))

    def _group_tags(self) -> None:
        """Tags tab: 2x resourcetags + 2x resourcetags_count, parallel —
        matching the real duplicate-call pattern observed in the HAR
        (two slightly different payloads per endpoint, fired together)."""
        self._run_batch([
            lambda: self._resourcetags(page_size=10, page_offset=0, tag_keys=[], keyword=""),
            lambda: self._resourcetags_count(),
            lambda: self._resourcetags(page_size=10, page_offset=0),
            lambda: self._resourcetags_count(tag_keys=[], keyword=""),
        ])

    def _drilldown_flow(self) -> None:
        self._group_vpc()
        self._group_cfn()
        self._group_tags()


if not _RESOURCE_DRILLDOWN_ENABLED:
    raise SystemExit(
        "resource_drilldown.enabled is false in config.yaml — "
        "nothing to run. Set it to true to execute this test."
    )
if _RESOURCE_DRILLDOWN_MODE != "standalone":
    logger.warning(
        "resource_drilldown.mode=%r is not yet supported by this file (only "
        "'standalone' is implemented) — running standalone anyway.",
        _RESOURCE_DRILLDOWN_MODE,
    )

# ---------------------------------------------------------------------------
# Event hook: detailed per-request failures CSV (full URL, not just name)
# ---------------------------------------------------------------------------


@events.test_start.add_listener
def on_test_start_failure_logger(environment, **kwargs) -> None:
    opts = getattr(environment, "parsed_options", None)
    csv_prefix = getattr(opts, "csv_prefix", None) if opts else None
    common.attach_failure_detail_logger(environment, csv_prefix, logger)


# ---------------------------------------------------------------------------
# Event hook: single_journey auto-exit (same watchdog as inventory_locustfile.py)
# ---------------------------------------------------------------------------

_FINISHED_STATES = (STATE_STOPPING, STATE_STOPPED, STATE_CLEANUP)


@events.test_start.add_listener
def on_test_start(environment, **kwargs) -> None:
    if _RUN_MODE != "single_journey":
        return
    runner = environment.runner
    if runner is None or isinstance(runner, WorkerRunner):
        return

    def _quit_when_all_users_done() -> None:
        while runner.user_count == 0:
            if runner.state in _FINISHED_STATES:
                return
            gevent.sleep(1)
        while runner.user_count > 0:
            if runner.state in _FINISHED_STATES:
                return
            gevent.sleep(1)
        logger.info("single_journey: all users have finished — stopping the test.")
        opts = getattr(environment, "parsed_options", None)
        if opts and getattr(opts, "headless", False):
            runner.quit()
        else:
            runner.stop()

    gevent.spawn(_quit_when_all_users_done)


# ---------------------------------------------------------------------------
# Event hook: auto-generate custom HTML report when --csv is used
# ---------------------------------------------------------------------------


@events.test_stop.add_listener
def on_test_stop(environment, **kwargs) -> None:
    """After the test run, generate the shared custom HTML report."""
    csv_prefix: Optional[str] = None
    try:
        opts = environment.parsed_options
        if opts:
            csv_prefix = getattr(opts, "csv_prefix", None)
    except Exception:
        pass

    if not csv_prefix:
        logger.info(
            "No --csv prefix configured; skipping custom HTML report. "
            "Pass --csv reports/resource_drilldown_stats to enable it."
        )
        return

    gevent.sleep(CSV_STATS_INTERVAL_SEC + CSV_STATS_FLUSH_INTERVAL_SEC + 1)

    stats_csv = Path(csv_prefix + "_stats.csv")
    if not stats_csv.exists():
        logger.warning(
            "Expected Locust stats CSV at %s — file not found; "
            "skipping custom HTML report.",
            stats_csv,
        )
        return

    if str(_HERE) not in sys.path:
        sys.path.insert(0, str(_HERE))

    try:
        import report_generator as rg  # noqa: PLC0415
        out = rg.generate(
            stats_csv,
            description=_cfg.get("description", ""),
            config_data=CFG,
            report_name=_cfg.get("report_name", ""),
        )
        logger.info("Custom HTML report  →  %s", out)
    except Exception as exc:
        logger.error("Failed to generate custom HTML report: %s", exc, exc_info=True)
