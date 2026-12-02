"""MSP Ops dashboard load test.

    locust -f scenarios/api/msp_ops/locustfile.py --headless --users 5 --spawn-rate 5 \\
      --csv reports/msp_ops --html reports/msp_ops.html

Options: --mc-config <file> (or MCPERF_CONFIG), --env <name>, --report-name <name>.
Flow logic lives in mcperf/api/msp_ops.py; settings in config.yaml next to this file.
"""

from pathlib import Path

from dotenv import load_dotenv

from mcperf.api.msp_ops import MspOpsConfig, MspOpsUser
from mcperf.locust import register_scenario

_HERE = Path(__file__).resolve().parent
load_dotenv(_HERE / ".env", override=False)

register_scenario(MspOpsUser, _HERE / "config.yaml", MspOpsConfig)
