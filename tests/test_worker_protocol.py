"""Command rendering, worker files, opaque logs and request validation."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from worker_cases import _request, _worker

from workjig import (
    CommandWorker,
    Request,
    RetryPolicy,
    Run,
)
from workjig.harness import prepare

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX executable script")


@pytest.mark.subprocess
def test_protocol_names_are_safe_inside_input_and_output_directories(tmp_path: Path) -> None:
    names = (
        "prompt.txt",
        "problem.json",
        "evidence.json",
        "stdout.log",
        "stderr.log",
        "inputs",
        "writable",
        "outputs",
    )
    worker = CommandWorker(
        (
            sys.executable,
            "-c",
            "import json, pathlib, shutil, sys; "
            "assert list(pathlib.Path(sys.argv[2]).iterdir()) == []; "
            "shutil.copytree(sys.argv[1], sys.argv[2], dirs_exist_ok=True); "
            "pathlib.Path(sys.argv[3]).write_text(json.dumps({'ok': True}))",
            "{input_dir}",
            "{output_dir}",
            "{evidence_file}",
        )
    )
    request = Request("names", "Copy inputs.", dict.fromkeys(names, "payload"), names, worker)
    with Run(tmp_path / "records", tmp_path) as run:
        result = run.call(request)
    assert result.status == "delivered"
    assert result.outputs == dict(request.inputs)
    assert result.launches[0].evidence == {"ok": True}
    with Run(tmp_path / "records", tmp_path) as run:
        assert run.call(request).reused


@pytest.mark.unit
def test_worker_argv_preserves_literal_braces(tmp_path: Path) -> None:
    worker = CommandWorker(
        (sys.executable, "-c", 'print({"x": 1})', "{output_dir_json}", "{prompt}")
    )
    prompt = tmp_path / "{input_dir}" / "prompt.txt"
    command = worker.command({"prompt": prompt, "input_dir": tmp_path / "other"})
    assert command == (sys.executable, "-c", 'print({"x": 1})', "{output_dir_json}", str(prompt))


@pytest.mark.unit
def test_prepare_groups_worker_written_paths_under_writable(tmp_path: Path) -> None:
    launch_dir = tmp_path / "launch-1"
    launch_dir.mkdir()
    worker = CommandWorker(
        (
            "tool",
            "{writable_dir}",
            "{output_dir}",
            "{problem_file}",
            "{evidence_file}",
            "{launch_dir}",
        ),
        evidence_file="custom-evidence.json",
    )
    request = Request("layout", "Do work.", {"in.txt": "hello"}, ("out.txt",), worker)
    paths, argv = prepare(request, launch_dir, tmp_path)
    writable = launch_dir / "writable"
    assert paths["writable_dir"] == writable
    assert paths["output_dir"] == writable / "outputs"
    assert paths["problem_file"] == writable / "problem.json"
    assert paths["evidence_file"] == writable / "custom-evidence.json"
    assert argv == (
        "tool",
        str(writable),
        str(writable / "outputs"),
        str(writable / "problem.json"),
        str(writable / "custom-evidence.json"),
        str(launch_dir),
    )
    assert writable.is_dir()
    assert (writable / "outputs").is_dir()
    assert list((writable / "outputs").iterdir()) == []
    assert list(writable.iterdir()) == [writable / "outputs"]
    assert (launch_dir / "prompt.txt").is_file()
    assert (launch_dir / "inputs" / "in.txt").read_text(encoding="utf-8") == "hello"


@pytest.mark.unit
@pytest.mark.parametrize(
    "name",
    ["outputs", "Outputs", "outputs.", "problem.json", "Problem.JSON", "problem.json.."],
)
def test_evidence_file_rejects_writable_sibling_collisions(name: str) -> None:
    with pytest.raises(ValueError, match="unsafe evidence file name"):
        CommandWorker(("echo",), evidence_file=name)


@pytest.mark.parametrize("exit_code, expected", [(0, "delivered"), (7, "process_error")])
@pytest.mark.subprocess
def test_generic_log_text_does_not_classify_usage_limits(
    tmp_path: Path, exit_code: int, expected: str
) -> None:
    # Generic streams are opaque bytes. Exercise both channels and all the
    # old phrase probes (including the chunk boundary) in the same launch.
    payload = (
        b"\xff" + b"x" * 65532 + b"Usage limit reached\nYou've hit your usage limit\n"
        b"Provider: USAGE LIMIT exceeded\nProvider: rate limit exceeded"
    )
    script = tmp_path / "worker.py"
    script.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "with Path('launches').open('a') as log: log.write('launch\\n')\n"
        "(Path(sys.argv[3]) / 'result.txt').write_text('candidate')\n"
        f"payload = {payload!r}\n"
        "sys.stdout.buffer.write(payload + b'out')\n"
        "sys.stderr.buffer.write(payload + b'err')\n"
        f"sys.exit({exit_code})\n"
    )
    request = _request(_worker(script), max_launches=2, retry=RetryPolicy(on=("process_error",)))
    records = tmp_path / "records"
    with Run(records, tmp_path) as run:
        result = run.call(request)
    count = 2 if expected == "process_error" else 1
    assert result.status == expected
    assert len(result.launches) == count
    assert result.outputs == ({"result.txt": "candidate"} if expected == "delivered" else {})
    for attempt in result.launches:
        assert attempt.returncode == exit_code
        directory = Path(attempt.launch_dir)
        assert (directory / "stdout.log").read_bytes() == payload + b"out"
        assert (directory / "stderr.log").read_bytes() == payload + b"err"
    with Run(records, tmp_path) as run:
        resumed = run.call(request)
    assert resumed.status == expected
    assert len(resumed.launches) == count
    assert (tmp_path / "launches").read_text().splitlines() == ["launch"] * count


@pytest.mark.subprocess
def test_timeout_is_not_classified_as_usage_limit(tmp_path: Path) -> None:
    message = "Usage limit reached"
    script = tmp_path / "worker.py"
    script.write_text(f"import time\nprint({message!r}, flush=True)\ntime.sleep(30)\n")
    with Run(tmp_path / "records", tmp_path) as run:
        result = run.call(_request(_worker(script), timeout=0.5))
    assert result.status == "timeout"
    assert len(result.launches) == 1
    assert result.launches[0].returncode != 0
    assert (Path(result.launches[0].launch_dir) / "stdout.log").read_text() == message + "\n"


@pytest.mark.parametrize("value", [0, -1, True, float("nan"), float("inf")])
@pytest.mark.unit
def test_invalid_timeout_rejected(value: object) -> None:
    with pytest.raises(ValueError):
        _request(CommandWorker(("echo",)), timeout=value)


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
@pytest.mark.unit
def test_invalid_launch_limit_rejected(value: object) -> None:
    with pytest.raises(ValueError):
        _request(CommandWorker(("echo",)), max_launches=value)


@posix_only
@pytest.mark.subprocess
def test_worker_path_selects_the_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for owner in ("controller", "worker"):
        tool = tmp_path / owner / "tool"
        tool.parent.mkdir()
        tool.write_text(
            f"#!{sys.executable}\n"
            "import sys\nfrom pathlib import Path\n"
            f"Path(sys.argv[1], 'answer.txt').write_text({owner!r})\n"
        )
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'controller'}{os.pathsep}{os.environ['PATH']}")
    worker = CommandWorker(("tool", "{output_dir}"), env={"PATH": str(tmp_path / "worker")})
    with Run(tmp_path / "records", tmp_path) as run:
        result = run.call(Request("job", "Write answer", {}, ("answer.txt",), worker))

    assert result.status == "delivered"
    assert dict(result.outputs) == {"answer.txt": "worker"}


@pytest.mark.subprocess
@pytest.mark.parametrize(
    ("target", "replacement"),
    [
        ("writable", "file"),
        ("outputs", "file"),
        pytest.param("writable", "symlink", marks=posix_only),
        pytest.param("outputs", "symlink", marks=posix_only),
    ],
)
def test_replaced_writable_or_outputs_dir_is_protocol_error(
    tmp_path: Path, target: str, replacement: str
) -> None:
    decoy = tmp_path / "decoy"
    (decoy / "outputs").mkdir(parents=True)
    (decoy / "outputs" / "answer.txt").write_text("forged", encoding="utf-8")
    (decoy / "answer.txt").write_text("forged", encoding="utf-8")
    (decoy / "problem.json").write_text(
        '{"kind":"usage_limit","message":"forged"}', encoding="utf-8"
    )
    (decoy / "evidence.json").write_text('{"forged":true}', encoding="utf-8")

    script = tmp_path / "tamper.py"
    script.write_text(
        "import shutil, sys\n"
        "from pathlib import Path\n"
        "path, decoy, kind = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]\n"
        "shutil.rmtree(path)\n"
        "if kind == 'symlink':\n"
        "    path.symlink_to(decoy, target_is_directory=True)\n"
        "else:\n"
        "    path.write_text('not a directory', encoding='utf-8')\n",
        encoding="utf-8",
    )
    token = "{writable_dir}" if target == "writable" else "{output_dir}"
    worker = CommandWorker((sys.executable, str(script), token, str(decoy), replacement))
    request = Request("tamper", "Write answer", {}, ("answer.txt",), worker)
    with Run(tmp_path / "records", tmp_path) as run:
        result = run.call(request)
    assert result.status == "protocol_error"
    assert result.outputs == {}
    assert result.launches[0].problem is None
    if target == "writable":
        assert result.launches[0].evidence is None
