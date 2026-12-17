"""The built screens are gitignored, so the wheel must pick them up through hatch `artifacts`."""
import subprocess
import sys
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
