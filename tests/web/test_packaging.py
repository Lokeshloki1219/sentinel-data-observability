"""The built screens are gitignored, so the wheel must pick them up through hatch `artifacts`."""
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INDEX = "sentinel/web/static/index.html"

pytestmark = pytest.mark.skipif(not (ROOT / INDEX).is_file(), reason="run `npm run build` in web/ first")


def test_wheel_contains_static(tmp_path):
    pytest.importorskip("hatchling")  # --no-build-isolation: no network, needs hatchling installed
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", str(ROOT), "--no-deps", "--no-build-isolation", "-w", str(tmp_path)],
        check=True, capture_output=True,
    )
    (wheel,) = tmp_path.glob("*.whl")
    assert INDEX in zipfile.ZipFile(wheel).namelist()


def test_sdist_contains_static(tmp_path):
    """pip builds a PyPI wheel from the sdist when it can't use ours, so the sdist ships the screens too."""
    pytest.importorskip("hatchling")
    subprocess.run([sys.executable, "-m", "hatchling", "build", "-t", "sdist", "-d", str(tmp_path)],
                   cwd=ROOT, check=True, capture_output=True)
    (sdist,) = tmp_path.glob("*.tar.gz")
    with tarfile.open(sdist) as t:
        names = t.getnames()
    assert f"{names[0].split('/')[0]}/{INDEX}" in names
    assert not any(n.split("/")[1] in {"docs", "site", "web", "tests", ".env.example"} for n in names if "/" in n)
