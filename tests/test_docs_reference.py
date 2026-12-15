"""The website's reference pages and the package must list the same settings and commands.

Settings read through a variable (not a string literal) are invisible to this scan;
if one is ever added, list it by hand in the test.
"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "site/src/content/docs/docs/reference"


def _is_environ(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "environ"
            and isinstance(node.value, ast.Name) and node.value.id == "os")


def _first_str(call: ast.Call) -> str | None:
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value
    return None


def settings_read_by_package() -> set[str]:
    names: set[str] = set()
    for path in (ROOT / "sentinel").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                f = node.func
                if (f.attr == "getenv" and isinstance(f.value, ast.Name) and f.value.id == "os") or (
                        f.attr == "get" and _is_environ(f.value)):
                    if (name := _first_str(node)):
                        names.add(name)
            elif isinstance(node, ast.Subscript) and _is_environ(node.value):
                if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                    names.add(node.slice.value)
    return names


def commands_of_cli() -> set[str]:
    tree = ast.parse((ROOT / "sentinel/cli.py").read_text(encoding="utf-8"))
    main = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "main")
    return {n.comparators[0].value for n in ast.walk(main)
            if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "command"
            and len(n.ops) == 1 and isinstance(n.ops[0], ast.Eq)
            and isinstance(n.comparators[0], ast.Constant) and isinstance(n.comparators[0].value, str)}


def test_every_setting_is_documented():
    page = (REF / "settings.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"^\|\s*`([^`]+)`\s*\|", page, re.M))  # first cell of a table row
    scanned = settings_read_by_package()
    assert scanned, "scan found no settings"
    assert documented, "settings.md has no table rows"
    missing = sorted(scanned - documented)
    assert not missing, f"settings missing from reference/settings.md: {missing}"
    unread = sorted(documented - scanned)
    assert not unread, f"reference/settings.md documents settings the package does not read: {unread}"


def test_every_command_is_documented():
    page = (REF / "cli.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"^## sentinel (\S+)\s*$", page, re.M))
    scanned = commands_of_cli()
    assert scanned, "scan found no commands"
    assert documented, "cli.md has no sentinel headings"
    missing = sorted(scanned - documented)
    assert not missing, f"commands missing from reference/cli.md: {missing}"
    unknown = sorted(documented - scanned)
    assert not unknown, f"reference/cli.md documents commands sentinel/cli.py does not have: {unknown}"
