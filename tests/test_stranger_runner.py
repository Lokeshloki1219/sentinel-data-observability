"""Unit tests for the stranger-tester runner (stranger_tests/). None of them needs Docker."""

import pytest

from stranger_tests.settings import ROLES, install_line, read_env, split_budget


def test_read_env(tmp_path):
    p = tmp_path / ".env"
    p.write_text('# c\nSTRANGER_ANTHROPIC_API_KEY="sk-x"\n\nGEMINI_API_KEY=g\n')
    assert read_env(p) == {"STRANGER_ANTHROPIC_API_KEY": "sk-x", "GEMINI_API_KEY": "g"}
    assert read_env(tmp_path / "missing") == {}


def test_split_budget_default_round():
    assert split_budget(15, [1, 2, 3, 4, 5]) == {1: 1.75, 2: 3.5, 3: 3.5, 4: 3.5, 5: 1.75}


def test_split_budget_two_testers_floors_to_cents():
    assert split_budget(15, [2, 5]) == {2: 9.33, 5: 4.66}


def test_split_budget_rejects():
    for args in ((1, [1]), (15, [9])):
        with pytest.raises(ValueError):
            split_budget(*args)


def test_install_line():
    assert install_line("github") == (
        'pip install "sentinel-observability[all] @ '
        'git+https://github.com/Lokeshloki1219/sentinel-data-observability@main"')
    with pytest.raises(ValueError, match="testpypi"):
        install_line("testpypi")


def test_roles():
    assert [r.id for r in ROLES.values() if r.builder] == [2, 3, 4]
    assert [r.id for r in ROLES.values() if r.needs_postgres] == [2]
