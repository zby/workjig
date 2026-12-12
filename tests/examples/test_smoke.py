"""Manual smoke-command validation; no harness is launched."""

import runpy
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
SMOKE = Path(__file__).resolve().parents[2] / "examples" / "smoke_harness.py"


@pytest.mark.parametrize(
    ("answer", "accepted"),
    [
        ("probe", True),
        ("probe\n", True),
        ("probe\r\n", True),
        ("probe\n\n", True),
        ("probe ", False),
        ("\nprobe", False),
        ("probe\nextra", False),
        ("", False),
    ],
)
def test_smoke_copy_ignores_only_trailing_line_endings(answer, accepted):
    matches_source = runpy.run_path(str(SMOKE))["_matches_source"]
    assert matches_source(answer, "probe\n") is accepted


def test_all_smoke_rejects_ambiguous_model_override(tmp_path):
    completed = subprocess.run(
        [sys.executable, str(SMOKE), "all", str(tmp_path / "unused"), "--model", "override"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert completed.returncode == 2
    assert "--model requires a single harness" in completed.stderr
    assert not (tmp_path / "unused").exists()
