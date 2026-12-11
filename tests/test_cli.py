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
