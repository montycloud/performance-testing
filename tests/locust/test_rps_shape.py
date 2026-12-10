import pytest

from mcperf.locust.rps_shape import RpsStage, build_rps_shape, parse_rps_stages


def test_parse_rps_stages_requires_at_least_one():
    with pytest.raises(ValueError, match="at least one"):
        parse_rps_stages(None)
    with pytest.raises(ValueError, match="at least one"):
        parse_rps_stages([])


def test_parse_rps_stages_rejects_non_positive_rps():
    with pytest.raises(ValueError, match="rps > 0"):
        parse_rps_stages([{"rps": 0, "duration_seconds": 60}])


def test_parse_rps_stages_only_last_may_be_indefinite():
    with pytest.raises(ValueError, match="Only the last"):
        parse_rps_stages([{"rps": 5}, {"rps": 10, "duration_seconds": 60}])


def test_parse_rps_stages_steady_and_ramp():
    steady = parse_rps_stages([{"rps": 20}])
    assert steady == (RpsStage(rps=20.0, duration_seconds=None),)

    ramp = parse_rps_stages([{"rps": 5, "duration_seconds": 60}, {"rps": 10, "duration_seconds": 60}])
    assert ramp == (
        RpsStage(rps=5.0, duration_seconds=60.0),
        RpsStage(rps=10.0, duration_seconds=60.0),
    )


def _shape_at(stages, elapsed_seconds, default_spawn_rate=10.0, run_time=None):
    shape_cls = build_rps_shape(lambda: stages, default_spawn_rate)
    shape = shape_cls()
    shape.start_time -= elapsed_seconds  # fake elapsed run time without sleeping
    if run_time is not None:
        # Mimics how Locust wires a shape instance to its runner/parsed CLI
        # options (see Environment.create_*_runner in locust/env.py): just
        # enough attribute nesting for _run_time_limit() to read --run-time.
        shape.runner = type("_FakeRunner", (), {
            "environment": type("_FakeEnvironment", (), {
                "parsed_options": type("_FakeOptions", (), {"run_time": run_time})(),
            })(),
        })()
    return shape.tick()


def test_tick_idles_at_one_user_until_stages_are_available():
    shape_cls = build_rps_shape(lambda: None, 10.0)
    assert shape_cls().tick() == (1, 1.0)


def test_tick_holds_steady_stage_indefinitely_without_run_time():
    stages = (RpsStage(rps=5, duration_seconds=None),)
    assert _shape_at(stages, 0) == (5, 10.0)
    assert _shape_at(stages, 10_000) == (5, 10.0)  # never stops on its own


def test_tick_run_time_stops_an_indefinite_steady_stage():
    # This is the fix for: Locust's own --run-time is only armed *after* a
    # shape-driven headless run's shape_greenlet.join() returns, which for a
    # steady (duration_seconds=None) stage never happens on its own -- so
    # --run-time would otherwise have no effect at all on this scenario.
    stages = (RpsStage(rps=5, duration_seconds=None),)
    assert _shape_at(stages, 29, run_time=30) == (5, 10.0)
    assert _shape_at(stages, 30, run_time=30) is None
    assert _shape_at(stages, 1000, run_time=30) is None


def test_tick_run_time_can_cut_a_ramp_short_before_its_last_stage():
    # --run-time is an absolute cap, same meaning it has for any other
    # (non-shape) scenario -- even if the configured ramp isn't finished yet.
    stages = (RpsStage(rps=5, duration_seconds=60), RpsStage(rps=10, duration_seconds=60))
    assert _shape_at(stages, 10, run_time=30) == (5, 10.0)
    assert _shape_at(stages, 30, run_time=30) is None


def test_tick_without_run_time_option_set_behaves_as_before():
    stages = (RpsStage(rps=5, duration_seconds=None),)
    assert _shape_at(stages, 10_000, run_time=None) == (5, 10.0)


def test_tick_walks_ramp_stages_and_stops_after_the_last():
    stages = (RpsStage(rps=5, duration_seconds=60), RpsStage(rps=10, duration_seconds=60))
    assert _shape_at(stages, 0) == (5, 10.0)
    assert _shape_at(stages, 59) == (5, 10.0)
    assert _shape_at(stages, 60) == (10, 10.0)
    assert _shape_at(stages, 119) == (10, 10.0)
    assert _shape_at(stages, 120) is None  # both durations elapsed -> stop


def test_tick_spawn_rate_is_at_least_the_target_user_count():
    stages = (RpsStage(rps=50, duration_seconds=None),)
    assert _shape_at(stages, 0, default_spawn_rate=10.0) == (50, 50)


def test_tick_spawn_rate_can_be_a_callable():
    stages = (RpsStage(rps=5, duration_seconds=None),)
    assert _shape_at(stages, 0, default_spawn_rate=lambda: 2.0) == (5, 5)
