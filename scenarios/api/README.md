# MontyCloud API load tests

Locust scenarios that replay real browser request waterfalls against the
MontyCloud API. Calls inside a batch fire in parallel; batches run in order.

| Scenario | Run | Flow code | What it covers |
|---|---|---|---|
| Main journey | `scenarios/api/journey/locustfile.py` | `mcperf/api/journey.py`, `mcperf/api/pages/`, `mcperf/api/chat.py` | Home Page → WAFR → optional Health Events → optional AI Chat (WebSocket) |
| Cost Dashboard | `scenarios/api/cost_dashboard/locustfile.py` | `mcperf/api/cost_dashboard.py` | 4 batches, Total Spend and Spend Trend once per date-range preset; optional v1-vs-v2 Redshift Data API A/B comparison |
| Inventory | `scenarios/api/inventory/locustfile.py` | `mcperf/api/inventory.py` | `/org/inventory-summary` by account, region and resource type |
| Inventory endpoint load | `scenarios/api/inventory_endpoint_load/locustfile.py` | `mcperf/api/inventory_endpoint_load.py` | Independent, continuously-paced load per Inventory endpoint (`/org/resources`, `/org/resources_paginated`, `/org/inventory-summary`, `/org/resource-governance-summary`), each with its own `weight`/throughput target instead of one shared journey |
| Resource Drilldown | `scenarios/api/resource_drilldown/locustfile.py` | `mcperf/api/resource_drilldown.py` | Inventory page VPC → CFN → Tags drilldown tabs: 2 sequential resource-type groups (`resources_paginated` + `resources`, parallel) then a Tags group (2x `resourcetags` + 2x `resourcetags_count`, parallel, raw-token POST auth) |
| Day2SDK | `scenarios/api/day2sdk/locustfile.py` | `mcperf/api/day2sdk.py` | Day2SDK public API GETs, grouped by API tag, key-pair auth |
| MSP Ops | `scenarios/api/msp_ops/locustfile.py` | `mcperf/api/msp_ops.py` | 8 batches: Customer Overview (widgets, opt-in full scan), Tenant List (view switches), Account List (4 status tabs, summary, provider filters), Tenant Detail, Export (last batch, enabled by default) |
| MCP | `scenarios/api/mcp/locustfile.py` | `mcperf/api/mcp.py` | Day2SDK via the MCP protocol (`POST /mcp`, JSON-RPC `tools/call`): chained `list_tenants` → `list_assessments` → `tenant_resources_summary` → `list_resources_by_type` → `get_health_events_summary` (random tenant/assessment each cycle), paced to a steady or ramped target calls/sec instead of `--users`/`--spawn-rate`. `list_findings` is disabled (commented out, see `mcperf/api/mcp.py` module docstring) |

Each scenario folder holds a one-call `locustfile.py` and its `config.yaml`.

## Setup

From the repo root (Python 3.10+):

```bash
pip install -e ".[locust]"
```

```bash
cp scenarios/api/users.csv.example scenarios/api/users.csv
```

Fill in `users.csv` (gitignored). Columns: `Name, Email, Password, New Password`.
Sign-in uses `Email` + `New Password`, falling back to `Password`. Day2SDK uses
key pairs from `scenarios/api/day2sdk/.env` instead (see its `.env.example`),
and MCP uses its own key pairs from `scenarios/api/mcp/.env` (see its
`.env.example`) — `MCP_X_API_KEY_N` / `MCP_AUTHORIZATION_N`, named after the
actual header names rather than Day2SDK's `AccessKey`/`SecretKey` wording.

## Running

```bash
python -m locust -f scenarios/api/journey/locustfile.py --headless \
  --users 10 --spawn-rate 2 --csv reports/journey --html reports/journey.html
```

Options every scenario accepts:

| Option | Effect |
|---|---|
| `--env stg1` | Target environment (`dev1`, `stg1`, `int1`, `eu`, `dev-eu`, `prd01`; `dev`/`stg` also work). Overrides `api.base_url`. |
| `--mc-config path.yaml` | Use another config file (or set `MCPERF_CONFIG`). |
| `--report-name name` | Overrides `report.report_name`. |
| `--csv <prefix>` | Required for the custom HTML report, which is written next to the CSV. |

Drop `--headless` to use the web UI at http://localhost:8089.

### Run modes (`load.run_mode`)

- **`single_journey`** — each user runs `load.iterations` journeys and stops; the
  test exits by itself once every user is done. Use with `--users N`, no `--run-time`.
- **`timed`** — users loop until `--run-time`; `iterations` is ignored.

`load.user_count` is how many CSV rows are loaded; `--users` is concurrency.
With `user_count: 10` and `--users 20`, the 10 accounts are reused round-robin.

### Target-rate scenarios (MCP)

The MCP scenario doesn't take `--users`/`--spawn-rate` at all — it targets a
steady or ramped aggregate request rate instead, via `mcp.rps_stages` in its
`config.yaml`:

```yaml
mcp:
  rps_stages:
    - rps: 20
      duration_seconds: null   # steady; run until --run-time or Ctrl-C
    # - rps: 5                # ramp example instead of the steady stage above
    #   duration_seconds: 60
    # - rps: 10
    #   duration_seconds: 60
```

```bash
python -m locust -f scenarios/api/mcp/locustfile.py --headless --env stg1 \
  --csv reports/mcp --html reports/mcp.html
```

A custom `LoadTestShape` (`mcperf/locust/rps_shape.py`) sets the simulated
user count to the active stage's `rps` and paces each user with
`constant_pacing(1.0)` between individual MCP calls, so aggregate throughput
approximates `rps` calls/sec (an approximation, not an exact token-bucket —
it degrades if backend latency exceeds ~1s per call). A ramp's last stage
ending stops the test automatically; only the *last* stage may omit
`duration_seconds`. Pass `--rps <N>` for a quick ad hoc steady run instead of
editing `config.yaml`.

## Sweeps

User-count ramp, one run per count (any scenario; extra args go to Locust):

```bash
python -m mcperf.runners.users_sweep --locustfile scenarios/api/inventory/locustfile.py --max-users 10
```

Chat-query sweep: the journey once per queries file listed in a manifest
(`scenarios/api/journey/executions/*.yaml`). Each run gets its own generated
config under `reports/sweep_configs/`; the scenario's `config.yaml` is never touched,
so sweeps can run in parallel from one checkout.

```bash
python -m mcperf.runners.chat_sweep --manifest scenarios/api/journey/executions/wafr.yaml --dry-run
```

```bash
python -m mcperf.runners.chat_sweep --manifest scenarios/api/journey/executions/wafr.yaml
```

Summarise a finished chat sweep into one CSV row per execution:

```bash
python -m mcperf.runners.execution_summary --manifest scenarios/api/journey/executions/wafr.yaml --reports-dir reports
```

## Reports

| Output | Where |
|---|---|
| Locust HTML | `--html` path |
| Locust CSV | `<csv prefix>_stats.csv`, `_failures.csv`, ... |
| Custom HTML | `custom_<report_name>_<timestamp>.html` next to the CSV |
| Session continuations | `<csv prefix>_session_timeouts.json` (journey with chat, when any occurred) |

Regenerate the custom report by hand:

```bash
python -m mcperf.reporting.locust_report --csv reports/journey_stats.csv
```

Every request name starts with a section prefix — `[Auth]`, `[HomePage]`, `[WAFR]`,
`[Health]`, `[Chat]`, `[Cost]`, `[Inventory]`, `[Day2SDK]`, `[MSPOps]`, `[MCP]` — and the custom report
groups rows by it. URLs with IDs use template names (`.../workload/{id}/findings`)
so repeated calls aggregate.

## Journey details

**Home Page / WAFR toggles.** `homepage.enabled` and `wafr.enabled` (both default `true`)
independently turn each flow on or off. Disabling one just skips its batches — Home
and WAFR don't have an `appended`/`standalone` mode like Health/Chat below, since
together they *are* the default journey. At least one of `homepage.enabled`,
`wafr.enabled`, `health.enabled`, `chat.enabled` must be true, or the journey has
nothing to run and `JourneyConfig.load_file` raises at start-up.

**Modes.** `health:` and `chat:` each have `enabled` and `mode`:

- `appended` — Home → think → WAFR → [think → Health] → [think → Chat]
- `standalone` — sign in → think → that flow only. If both are standalone, chat wins.

**Health Events** mirrors the HAR waterfall: policies; summary + open breakdown in
parallel; closed and upcoming breakdowns; two event lists; then timelines and
affected resources for a random open event, in parallel. With no open events the
last step is skipped with a warning.

**AI Chat** opens one WebSocket per call to `chat.ws_base_url` with the user's
token and own `OrganizationId`, sends one random query from `chat.queries_file`
with **every** tenant in `chat.tenants_file` as `tenant_scope`, and reads frames
until `PROMPT_STATUS: ENDED` or `chat.timeout_seconds`.

- Metrics: `[Chat] time_to_first_token` (first REASONING frame) and
  `[Chat] full_response` (carries pass/fail).
- A top-level `PROMPT_STATUS` ERROR or REJECTED fails the call at once.
- "Endpoint request timed out" from API Gateway is a warning; reading continues.
- `SESSION_TIME_LIMIT_REACHED`: a new connection sends `"yes Continue"` on the
  same `thread_id`, up to `chat.max_session_retries` times per call. Counts per
  user appear in the report.
- `chat.transcript_log` records every frame; blank disables it.
- One query per connection; multi-turn on one connection is not implemented.

## Cost Dashboard details

**v1 vs v2 (Redshift Data API POC, MCPLAT-35131).** Set `cost_dashboard.v2.enabled: true`
to fire v2 counterparts (`.../v2` paths) alongside every v1 call that has one
(cost-dashboard, cost-summary, resource-summary, spend-trend,
spend-breakdown-summary) — same filters, same batch, named `"<name> (v2)"`.
Endpoints with no v2 counterpart (lookup, region-summary, cost-by-charge-type,
lookup-tag-keys, resource-count) are unaffected. The custom HTML report adds a
"v1 vs v2 Comparison" table (avg response time delta, ms and %) when both rows
are present; default `false` has zero impact on existing v1-only runs/reports.

## MSP Ops details

Replays the MSP Ops dashboard waterfall (customer/tenant/account analytics
endpoints), derived from 2 stg1 + 3 dev1 HAR captures (the dev1 captures,
2026-12-02/03, show the product has grown richer Overview widgets since the
original stg1 captures — batches below reflect the current product):

1. **Customer Overview bootstrap** (parallel) — `customer/overview`,
   `customer/accounts/summary`, a sorted/paginated `customer/accounts` fetch
   (`overview_limit`/`overview_sort_by`/`overview_sort_order`), 3 "recently
   onboarded" widgets (`msp_ops.onboarded_statuses`, filtered to this month),
   a sorted/paginated `customer/aggregated/tenants` fetch,
   `customer/tenants/filter-options`, `customer/accounts/filter-options`,
   3 account-type breakdown widgets (`msp_ops.account_type_breakdown`,
   `msp_ops.account_type_provider`), and a permissions-breakdown widget
   (`msp_ops.permissions_breakdown`, default `Basic`+`Advanced`).
1. **(opt-in) Full dataset sweep** — `msp_ops.overview_full_scan.enabled`
   (default `false`) replicates the Overview page auto-paginating the entire
   accounts/tenants dataset in the background once `total_count` is known.
   Disabled by default since it multiplies request volume with org size.
2. **Tenant List landing + view switch** — landing on the page re-fetches
   `customer/aggregated/tenants` at `limit=pagination_limit` (confirmed via a
   later HAR capture — NOT reused from Batch 1's sorted/`overview_limit` fetch),
   then one call per `msp_ops.views` (default `by_cloud`, `aws`, `azure`),
   sequential with think time between (tab switching). `aws`/`azure` views
   also fire a paired `tenants/filter-options?cloud_provider=<view>` call first.
3. **Account List bootstrap** — `customer/accounts?status=<first msp_ops.account_statuses
   entry>` alone (confirmed via HAR capture that the landing tab does NOT
   re-fetch `accounts/filter-options` here — it's already cached from Batch 1's
   base `accounts/filter-options` call).
4. **Account List status tabs** — one call per remaining `msp_ops.account_statuses`
   (default `pending`, `connection_errors`, `action_required`), sequential with think time.
5. **Account List summary** — one call per `msp_ops.account_statuses` (parallel).
6. **Account List provider filter switch** — one group per `msp_ops.providers`
   (default `aws`, `azure`), sequential: `accounts/filter-options?cloud_provider=X`
   paired with the first status, then the remaining statuses one at a time.
7. **Tenant Detail** — a `tenant_id` is picked from Batch 1's `aggregated/tenants`
   response rows (`msp_ops.tenant_selection: random|root|child`), then
   `tenants/{id}/overview`, then — with probability `msp_ops.accounts_tab_visit_pct`
   (only some HAR captures showed this call) — `tenants/{id}/accounts`.
8. **Export** (last batch, enabled by default via `msp_ops.export.enabled`) — `POST
   customer/{view}/tenants/export` + `POST customer/{view}/accounts/export` per
   configured `msp_ops.export.views` (default `aggregated`, `by_cloud`, `aws`,
   `azure`), `msp_ops.export.formats` (default `XLS`), and optional
   `msp_ops.export.filters` (empty by default), async-triggering an export.
   Body `{"export_format": <format>, "filters": [...]}` and the
   `Authorization: Bearer <token>` header scheme (unlike every other call in
   this framework, which sends the raw token) were confirmed via a direct
   curl test against `.../customer/aggregated/tenants/export` (2026-12-03).
   `accounts/export` and the `by_cloud`/`aws`/`azure` views are assumed
   symmetric by inference, not independently confirmed. Each iteration
   triggers a **real** async export job in the target org (one per configured
   view/format) — set `export.enabled: false` to opt out.

`msp_ops.account_statuses` values (lowercase) match what the browser actually
sends; the accounts list filter only matches rows whose stored status is
exactly `"Connected"` (capitalized), so this is intentionally replicating real
traffic, not a typo.

**Unverified/open items**, flagged in code comments too: the account-type
breakdown widget (Batch 1) has only ever been observed for `cloud_provider=aws`;
the permissions-breakdown widget (Batch 1, `msp_ops.permissions_breakdown`) has
only ever been observed with ONE value (`Basic` or `Advanced`) per real HAR
session, never both together — modeled as both by default for widget coverage
since it's unclear whether both fire as a pair or only one does.

## Resource Drilldown details

Ported from the old (pre-restructure) `resource_drilldown_locustfile.py`.
Simulates a user clicking through the Inventory page's VPC → CFN → Tags
resource-type drilldown tabs, derived from HAR analysis. Three groups run
strictly sequentially, each group's calls firing in parallel:

1. **VPC group** — `GET /org/resources_paginated` (`ResourceType=Vpc`) +
   `GET /org/resources` (`ResourceType=resource_drilldown.batch_a_org_resource_type`).
2. **CFN group** — same pair, `ResourceType=Cfn`.
3. **Tags group** — 2x `POST /org/resourcetags` + 2x `POST /org/resourcetags_count`.
   Both endpoints dispatch to a read-only `getTagList` query server-side despite
   using POST (their filter payload doesn't fit a URL query string) — the two
   near-identical payloads per endpoint are both fired intentionally, replicating
   the real duplicate-call pattern observed in the HAR rather than deduping it.
   Unlike MSP Ops' export POSTs (`Bearer <token>`, confirmed via curl), these two
   endpoints use the framework's normal raw-token auth header, same as every GET
   call — so `call_post(..., bearer=False)` is used here (see
   `mcperf/locust/http.py`'s `authenticated_post(bearer=...)`).

Request names are prefixed `[Inventory]` (same page/domain as
`mcperf/api/inventory.py`) so they land in the existing Inventory report
section — no `mcperf/reporting/locust_report.py` changes needed.

> **Known backend behavior** (from the original HAR-derived investigation):
> `/org/resourcetags` has been observed to return HTTP 504 under load in QA —
> a genuine backend characteristic this test surfaces, not a test bug.

## Adding a scenario

1. `mcperf/api/<flow>.py`: `<Flow>Config(ScenarioConfig)` for its config section
   and `<Flow>User(MontyCloudUser)` implementing `run_flow()` with
   `self.call(...)` / `self.run_batch(...)`. Prefix request names `[<Flow>]`.
   Reuse `mcperf/api/pages/` if the flow includes an existing page.
2. `scenarios/api/<flow>/locustfile.py` (one `register_scenario(...)` call) and `config.yaml`.
3. Add the `[<Flow>]` section to `mcperf/reporting/locust_report.py` (row bucketing,
   section list, card, CSS) until the section registry lands.
4. A test under `tests/`; `tests/scenarios/` runs scenarios against a local mock API.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Users CSV not found` | Create `scenarios/api/users.csv`, or fix `load.users_csv` |
| `signin failed: HTTP 401` | Check `Email` / `New Password` in the CSV |
| `No DAY2SDK credentials found` | Add key pairs to `scenarios/api/day2sdk/.env` |
| `No MCP credentials found` | Add key pairs to `scenarios/api/mcp/.env` |
| `No WAFR workloads returned` | The user has no PENDING workloads in that environment |
| No custom HTML report | Pass `--csv <prefix>` |
| `chat.ws_base_url is not configured` | Set it, or disable chat |
| Chat times out | Raise `chat.timeout_seconds`; check the WebSocket URL and token |
