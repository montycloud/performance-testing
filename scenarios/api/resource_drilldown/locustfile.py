"""Inventory — Resource Drilldown (VPC -> CFN -> Tags) load test.

    locust -f scenarios/api/resource_drilldown/locustfile.py --headless --users 5 --spawn-rate 5 \\
      --csv reports/resource_drilldown --html reports/resource_drilldown.html

Options: --mc-config <file> (or MCPERF_CONFIG) to use another config file.
Flow logic lives in mcperf/api/resource_drilldown.py; settings in config.yaml next to this file.
"""

from pathlib import Path

from dotenv import load_dotenv

from mcperf.api.resource_drilldown import ResourceDrilldownConfig, ResourceDrilldownUser
from mcperf.locust import register_scenario

_HERE = Path(__file__).resolve().parent
load_dotenv(_HERE / ".env", override=False)

register_scenario(ResourceDrilldownUser, _HERE / "config.yaml", ResourceDrilldownConfig)
