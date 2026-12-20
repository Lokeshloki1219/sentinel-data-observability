"""The ``sentinel`` command: dispatch, the dashboard launch and its install hint."""

import sys
from pathlib import Path

import pytest

from sentinel import cli


def test_try_hands_its_arguments_to_the_sample_runner(capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["try", "--help"])
    assert stop.value.code == 0
    assert "usage: sentinel try" in capsys.readouterr().out


def test_dashboard_runs_the_packaged_app_with_its_theme_and_extra_options(monkeypatch):
    calls = []

    def call(cmd):
        calls.append(cmd)
        return 0

    monkeypatch.setattr(cli.subprocess, "call", call)
    assert cli.main(["dashboard", "--server.port=9999"]) == 0
    (cmd,) = calls
    assert cmd[:4] == [sys.executable, "-m", "streamlit", "run"]
    assert Path(cmd[4]) == Path(cli.__file__).resolve().parent / "dashboard" / "app.py" and Path(cmd[4]).is_file()
    assert "--theme.base=dark" in cmd and cmd[-1] == "--server.port=9999"
    assert "--server.address=localhost" in cmd  # it can approve actions: not open to the network by default


def test_every_theme_setting_is_a_streamlit_option():
    from streamlit import config as streamlit_config
    streamlit_config.get_option("theme.base")  # loads the option table
    assert set(cli.THEME) <= set(streamlit_config._config_options)


def test_dashboard_without_streamlit_names_the_extra(monkeypatch, capsys):
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None)
    assert cli.main(["dashboard"]) == 1
    assert "pip install 'sentinel-observability[dashboard]'" in capsys.readouterr().err


@pytest.mark.parametrize("argv, code", [(["--help"], 0), ([], 2), (["serve"], 2)])
def test_usage_for_help_no_command_or_an_unknown_one(argv, code, capsys):
    assert cli.main(argv) == code
    out = capsys.readouterr()
    assert "usage: sentinel <command>" in (out.out if code == 0 else out.err)


def test_the_readme_example_runs_as_written(tmp_path):
    """The README's contract and observe_run example, run from a fresh folder like a team would."""
    import re
    import subprocess
    repo = Path(__file__).resolve().parent.parent
    readme = (repo / "README.md").read_text(encoding="utf-8")
    section = readme.split("### Use Sentinel in your own pipeline", 1)[1]
    found = [re.search(rf"```{lang}\n(.*?)```", section, re.S) for lang in ("yaml", "python")]
    assert all(found), "README's 'Use Sentinel in your own pipeline' section needs a yaml block and a python block"
    contract, example = (m[1] for m in found)
    (tmp_path / "contracts").mkdir()
    (tmp_path / "contracts" / "orders.yaml").write_text(contract)
    env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("SENTINEL_")}
    env["PYTHONPATH"] = str(repo)
    out = subprocess.run([sys.executable, "-c", example], cwd=tmp_path, env=env,
                         capture_output=True, text=True, check=True).stdout
    assert "orders" in out and "null" in out  # the missing customer_id is reported
    assert (tmp_path / "data" / "sentinel.duckdb").exists()


def test_try_runs_without_the_memory_extra_and_names_the_llm_extra(monkeypatch, capsys):
    import sentinel.memory.store as memory
    import sentinel.reasoning.reporter as reporter
    from sentinel import samples
    from sentinel.config import config

    monkeypatch.setattr(config, "DB_URL", ":memory:")
    monkeypatch.setattr(memory, "chromadb", None)  # as on `pip install sentinel-observability`
    seen = {}
    monkeypatch.setattr(samples, "run_wiki", lambda store, intent, w, m, run_kw, fault: seen.update(run_kw))
    assert cli.main(["try", "wiki_rc", "--minutes", "1"]) == 0
    assert seen["memory_store"] is None
    assert "sentinel-observability[memory]" in capsys.readouterr().err

    monkeypatch.setattr(reporter, "anthropic", None)
    monkeypatch.setattr(config, "LLM_PROVIDER", "claude")
    with pytest.raises(SystemExit) as stop:
        cli.main(["try", "wiki_rc", "--minutes", "1", "--llm"])
    assert stop.value.code == 2
    assert "sentinel-observability[llm]" in capsys.readouterr().err


def test_web_without_its_extra_prints_the_install_hint(monkeypatch, capsys):
    real = cli.importlib.util.find_spec
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None if name == "fastapi" else real(name))
    assert cli.main(["web"]) == 1
    assert "pip install 'sentinel-observability[web]'" in capsys.readouterr().err


def test_all_extra_includes_the_web_app():
    """The trial guide installs [all] and then opens sentinel web."""
    import tomllib

    pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    extras = tomllib.loads(pyproject)["project"]["optional-dependencies"]
    assert "web" in extras["all"][0].split("[")[1].rstrip("]").split(",")
