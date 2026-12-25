"""Engine and depth settings can be lowered from the environment, so the app
fits a small host such as Render's free instance (see render.yaml)."""
from pathlib import Path

import yaml

import chessstats.engine as engine_mod

ROOT = Path(__file__).resolve().parent.parent


def test_engine_env_int_parsing(monkeypatch):
    monkeypatch.setenv("X_TEST", "3")
    assert engine_mod._env_int("X_TEST", 9) == 3
    monkeypatch.setenv("X_TEST", "0")
    assert engine_mod._env_int("X_TEST", 9) == 1        # never below 1
    monkeypatch.setenv("X_TEST", "lots")
    assert engine_mod._env_int("X_TEST", 9) == 9        # bad value -> default
    monkeypatch.delenv("X_TEST")
    assert engine_mod._env_int("X_TEST", 9) == 9


def test_render_blueprint_uses_the_free_plan_and_small_engine_settings():
    text = (ROOT / "render.yaml").read_text()
    for line in ("runtime: docker", "plan: free", "healthCheckPath: /",
                 "key: CHESSCOM_CONTACT", "key: ENGINE_THREADS",
                 "key: RATE_LIMIT_TRUSTED_PROXIES"):
        assert line in text


def test_render_blueprint_deploys_only_after_ci_passes():
    config = yaml.safe_load((ROOT / "render.yaml").read_text())
    assert config["services"][0]["autoDeployTrigger"] == "checksPass"


def test_render_blueprint_caps_depth_and_queued_warm_runs():
    text = (ROOT / "render.yaml").read_text()
    assert 'key: MAX_DEPTH\n        value: "10"' in text
    assert 'key: WARM_QUEUE_MAX\n        value: "2"' in text


def test_render_blueprint_keeps_progress_in_the_browser():
    text = (ROOT / "render.yaml").read_text()
    assert "key: PROGRESS_STORE\n        value: browser" in text


def test_app_env_int_lower_bound(monkeypatch):
    import app as app_module
    monkeypatch.setenv("X_TEST", "0")
    assert app_module._env_int("X_TEST", 9) == 1
    assert app_module._env_int("X_TEST", 9, lo=0) == 0      # e.g. WARM_QUEUE_MAX
