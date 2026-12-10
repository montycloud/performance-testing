"""MCP tools/call performance test (Day2SDK via the MCP protocol).

    locust -f scenarios/api/mcp/locustfile.py --headless --env stg \\
      --csv reports/mcp --html reports/mcp.html

Steady/ramped request rate is driven by mcp.rps_stages in config.yaml (see
its comments), not --users/--spawn-rate -- a custom LoadTestShape (McpShape,
mcperf/locust/rps_shape.py) controls the simulated user count directly, so
--users/--spawn-rate are not needed on the command line at all. Pass --rps
<N> for a quick ad hoc steady run instead of editing config.yaml.

Needs MCP_X_API_KEY_<N> / MCP_AUTHORIZATION_<N> in the environment or in
.env next to this file (see .env.example).
Options: --mc-config <file> (or MCPERF_CONFIG), --env <name>, --report-name <name>, --rps <N>.
Flow logic lives in mcperf/api/mcp.py; settings in config.yaml next to this file.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv
from locust import events

from mcperf.api.mcp import McpConfig, McpShape, McpUser  # noqa: F401 (McpShape: Locust discovers it by import)
from mcperf.locust import register_scenario
from mcperf.locust.rps_shape import RpsStage

_HERE = Path(__file__).resolve().parent
load_dotenv(_HERE / ".env", override=False)

register_scenario(McpUser, _HERE / "config.yaml", McpConfig)


@events.init_command_line_parser.add_listener
def _add_rps_arg(parser, **_kwargs) -> None:
    parser.add_argument(
        "--rps",
        type=float,
        default=None,
        help="Ad hoc steady target calls/sec, overriding config.yaml's mcp.rps_stages with one indefinite stage.",
    )


@events.init.add_listener
def _apply_rps_override(environment, **_kwargs) -> None:
    # Registered after register_scenario()'s own events.init listener (see
    # mcperf/locust/scenario.py), so McpUser.cfg is already loaded here.
    rps = getattr(environment.parsed_options, "rps", None)
    if rps:
        McpUser.cfg = replace(McpUser.cfg, rps_stages=(RpsStage(rps=rps, duration_seconds=None),))
