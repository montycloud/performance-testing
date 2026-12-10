"""Steady or staged (ramped) request-rate control via a custom LoadTestShape.

Locust has no native "hold N requests/sec" option -- spawning is always by
user count. The standard workaround (used here, and reusable by any future
rate-targeted scenario) is:

  1. Pace each user with wait_time = constant_pacing(1.0) between individual
     calls, so each user attempts ~1 call/sec.
  2. Drive the *user count* itself from a LoadTestShape so user_count ==
     target rps for the active stage.

This gives an approximate aggregate rate (user_count requests/sec), not an
exact token-bucket: it degrades if per-request latency exceeds ~1s (fewer
than 1 call/sec/user actually fires) -- the same caveat already documented
for inventory_endpoint_load's constant_throughput() usage.

A ramp (several RpsStage entries, each with a duration_seconds) ends the test
by itself once every stage's duration has elapsed (tick() returns None). A
single stage with duration_seconds=None holds steady until the run is
stopped externally (--run-time or Ctrl-C), same as any other scenario.

--run-time needs special handling here: Locust's own --run-time timer is
normally armed only *after* a headless run's startup sequence finishes, but
for a shape-driven test that sequence blocks on `shape_greenlet.join()` until
the shape's own tick() returns None -- which, for a steady/indefinite stage,
never happens on its own. Left alone, --run-time would silently have no
effect on this scenario at all. tick() below reads
environment.parsed_options.run_time itself and stops once it elapses, so
--run-time keeps working as documented regardless of the configured stages.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from locust import LoadTestShape


@dataclass(frozen=True)
class RpsStage:
    """One ramp step: hold *rps* for *duration_seconds* (None = indefinite)."""

    rps: float
    duration_seconds: float | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RpsStage:
        rps = float(d.get("rps", 0))
        if rps <= 0:
            raise ValueError(f"rps_stages entry must have rps > 0, got {d.get('rps')!r}.")
        duration = d.get("duration_seconds")
        return cls(rps=rps, duration_seconds=None if duration is None else float(duration))


def parse_rps_stages(raw: list[dict[str, Any]] | None) -> tuple[RpsStage, ...]:
    """Parse a config.yaml `rps_stages:` list.

    Only the *last* stage may have duration_seconds null/omitted -- an
    indefinite stage any earlier would make every later stage unreachable.
    """
    if not raw:
        raise ValueError("rps_stages must have at least one entry.")
    stages = tuple(RpsStage.from_dict(d) for d in raw)
    for stage in stages[:-1]:
        if stage.duration_seconds is None:
            raise ValueError(
                "Only the last rps_stages entry may omit duration_seconds "
                "(an indefinite stage would make later stages unreachable)."
            )
    return stages


def build_rps_shape(
    get_stages: Callable[[], tuple[RpsStage, ...] | None],
    default_spawn_rate: float | Callable[[], float] = 10.0,
) -> type[LoadTestShape]:
    """Build a LoadTestShape subclass that walks get_stages() against elapsed
    run time.

    *get_stages* is called on every tick (not once), since the shape class is
    instantiated by Locust at locustfile-import time, before
    register_scenario's events.init listener has loaded the scenario config
    -- it should return None until then. *default_spawn_rate* may likewise be
    a plain number or a zero-arg callable (e.g. reading a not-yet-loaded
    cfg.ramp_spawn_rate lazily).

    user_count for the active stage is max(1, round(stage.rps)) (see module
    docstring: pairs with wait_time=constant_pacing(1.0) so aggregate
    throughput approximates stage.rps requests/sec). spawn_rate is high
    enough that a ramp's stage transitions happen quickly relative to each
    stage's duration.

    --run-time (see module docstring) is honored as an absolute cap on top of
    whatever get_stages() returns: it can stop a steady/indefinite stage that
    would otherwise run forever, and can also cut a ramp short before its
    later stages are reached -- the same "hard stop after N seconds" meaning
    --run-time has for every other (non-shape) scenario.
    """

    class _RpsShape(LoadTestShape):
        def tick(self) -> tuple[int, float] | None:
            stages = get_stages()
            if not stages:
                return 1, 1.0  # config not loaded yet; idle at 1 user until it is

            elapsed = self.get_run_time()
            run_time_limit = self._run_time_limit()
            if run_time_limit is not None and elapsed >= run_time_limit:
                return None  # --run-time elapsed -- stop even an indefinite stage

            min_spawn_rate = default_spawn_rate() if callable(default_spawn_rate) else default_spawn_rate
            cursor = 0.0
            for stage in stages:
                user_count = max(1, round(stage.rps))
                spawn_rate = max(min_spawn_rate, user_count)
                if stage.duration_seconds is None or elapsed < cursor + stage.duration_seconds:
                    return user_count, spawn_rate
                cursor += stage.duration_seconds
            return None  # every stage's duration elapsed -- stop the test

        def _run_time_limit(self) -> float | None:
            """--run-time in seconds, read straight from Locust's parsed CLI
            options -- see the module docstring for why tick() has to apply
            it itself instead of relying on Locust's normal --run-time timer.
            """
            environment = getattr(self.runner, "environment", None)
            parsed_options = getattr(environment, "parsed_options", None)
            run_time = getattr(parsed_options, "run_time", None)
            return float(run_time) if run_time else None

    return _RpsShape
