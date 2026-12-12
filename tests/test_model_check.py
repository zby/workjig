"""Deterministic launch evidence and workflow policy; no model calls."""

import json
import runpy
import sys
from pathlib import Path

import pytest

from workjig import (
    CommandWorker,
    LaunchRecord,
    ModelVerdict,
    Request,
    RetryPolicy,
    Run,
    check_model,
    read_run,
)

CLAUDE = "claude-stream-json"
ANSWER = {"type": "assistant", "message": {"model": "small-v1"}}
SUCCESS = {"type": "result", "subtype": "success", "is_error": False}
SETTLED = {"type": "agent_settled", "aborted": False}


def pi_message(**fields):
    return {
        "type": "message_end",
        "message": {"role": "assistant", "model": "fast", "stopReason": "stop", **fields},
    }


@pytest.fixture
def launch(tmp_path):
    return LaunchRecord(
        launch_id="fixture",
        launch_dir=str(tmp_path),
        status="delivered",
        argv=("fixture", "--model", "fast"),
        evidence={"served_model": "small-v1"},
        pid=123,
        returncode=0,
        started_at="2026-01-01T10:00:00Z",
        finished_at="2026-01-01T10:00:01Z",
    )


def log(launch, *events):
    Path(launch.launch_dir, "stdout.log").write_text(
        "\n".join(json.dumps(event) if isinstance(event, dict) else event for event in events),
        encoding="utf-8",
    )


@pytest.mark.unit
def test_exact_ids_including_usage_and_canonical_names(launch):
    usage = {"small-v1": {"canonicalModel": "small"}, "other": {}}
    log(launch, ANSWER, dict(SUCCESS, modelUsage=usage))
    allowed = {"small-v1", "small", "other"}
    result = check_model(launch, protocol=CLAUDE, allowed_models=allowed)
    assert result == ModelVerdict(
        "match",
        frozenset(allowed),
        frozenset(
            {"assistant.message.model", "result.modelUsage", "result.modelUsage.canonicalModel"}
        ),
    )
    for model in allowed:
        assert (
            check_model(launch, protocol=CLAUDE, allowed_models=allowed - {model}).verdict
            == "mismatch"
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("protocol", "events"),
    [
        (CLAUDE, [{"type": "assistant", "message": {"model": "small-v10"}}, ANSWER, SUCCESS]),
        (
            "pi-json",
            [pi_message(responseModel="small-v10"), pi_message(responseModel="small-v1"), SETTLED],
        ),
    ],
)
def test_earlier_disallowed_use_not_hidden_by_last_message(launch, protocol, events):
    log(launch, *events)
    result = check_model(launch, protocol=protocol, allowed_models={"small-v1"})
    assert result.verdict == "mismatch"
    assert result.observed_models == {"small-v1", "small-v10"}


@pytest.mark.unit
def test_saved_claude_local_provider_stream(launch):
    captures = Path(__file__).parents[1] / "adr/evidence/terminal-failures/captures"
    log(launch, (captures / "claude-success/stdout.jsonl").read_text(encoding="utf-8"))
    ids = {"claude-haiku-4-5-20251001", "claude-haiku-4-5"}
    result = check_model(launch, protocol=CLAUDE, allowed_models=ids)
    assert result.verdict == "match"
    assert result.observed_models == ids


@pytest.mark.unit
def test_pi_only_served_model_counts(launch):
    log(launch, pi_message(responseModel="small-v1"), SETTLED)
    result = check_model(launch, protocol="pi-json", allowed_models={"small-v1"})
    assert result.verdict == "match"
    assert result.observed_models == {"small-v1"}
    assert result.sources == {"message_end.message.responseModel"}
    assert check_model(launch, protocol="pi-json", allowed_models={"fast"}).verdict == "mismatch"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("protocol", "events"),
    [
        (CLAUDE, []),
        (CLAUDE, [ANSWER]),
        (CLAUDE, [ANSWER, "bad JSON", SUCCESS]),
        (CLAUDE, ['{"type":"assistant","message":{"model":"x","model":"small-v1"}}', SUCCESS]),
        (CLAUDE, [ANSWER, dict(SUCCESS, modelUsage=["small-v1"])]),
        (CLAUDE, [ANSWER, dict(SUCCESS, modelUsage={"small-v1": None})]),
        (CLAUDE, [ANSWER, {"type": "assistant", "message": {}}, SUCCESS]),
        (CLAUDE, [dict(ANSWER, parent_tool_use_id="child"), SUCCESS]),
        (CLAUDE, [dict(SUCCESS, modelUsage={"small-v1": {}})]),
        (CLAUDE, [dict(SUCCESS, result="I am small-v1", session_id="small-v1")]),
        (CLAUDE, [ANSWER, SUCCESS, SUCCESS]),
        (CLAUDE, [{"type": "assistant", "message": {"model": "<synthetic>"}}, SUCCESS]),
        ("pi-json", [pi_message(), SETTLED]),
        ("pi-json", [pi_message(responseModel="small-v1"), pi_message(), SETTLED]),
        ("pi-json", [pi_message(responseModel="small-v1"), {"type": "agent_end"}]),
        (
            "codex-json",
            [{"type": "thread.started", "thread_id": "fast"}, {"type": "turn.completed"}],
        ),
        ("agy-stream-json", [{"event": "init", "init": {"model": "fast"}}]),
        (None, [ANSWER, SUCCESS]),
    ],
)
def test_insufficient_evidence(launch, protocol, events):
    log(launch, *events)
    assert (
        check_model(launch, protocol=protocol, allowed_models={"small-v1", "fast"}).verdict
        == "unknown"
    )


@pytest.mark.unit
@pytest.mark.parametrize("invalid", [set(), "fast", {" "}, {1}, None])
def test_invalid_policy(launch, invalid):
    with pytest.raises(ValueError, match="allowed_models"):
        check_model(launch, protocol=CLAUDE, allowed_models=invalid)


@pytest.mark.subprocess
def test_role_selection_example(tmp_path, capsys):
    script = Path(__file__).parents[1] / "examples" / "worker_selection.py"
    runpy.run_path(str(script))["demonstrate"](tmp_path)
    output = capsys.readouterr().out
    assert "Unknown role: no launch" in output
    assert "First delivery: match" in output
    assert "Replay withheld: mismatch" in output
    calls = read_run(tmp_path / "records").calls
    assert len(calls) == 2 and all(len(call.launches) == 1 for call in calls)
    assert len({call.worker.argv for call in calls}) == 2


@pytest.mark.subprocess
@pytest.mark.parametrize("retain", [True, False])
def test_check_only_answering_retry_and_replay(tmp_path, retain):
    script = """
import json, sys
from pathlib import Path
first = not Path('started').exists()
Path('started').touch()
model = 'other' if first else 'small-v1'
print(json.dumps({'type': 'assistant', 'message': {'model': model}}))
print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False}))
if first:
    sys.exit(1)
(Path(sys.argv[1]) / 'answer').write_text('inspectable')
"""
    workers = {
        "light": CommandWorker(
            (sys.executable, "-c", script, "{output_dir}"), output_protocol=CLAUDE
        )
    }
    request = Request(
        "draft",
        "Write",
        {},
        ("answer",),
        workers["light"],
        max_launches=3,
        retry=RetryPolicy(on=("process_error",)),
    )
    records = tmp_path / "records"
    with Run(records, tmp_path, retain_logs=retain) as run:
        result = run.call(request)
    failed, delivered = result.launches
    assert failed.argv[:-1] == delivered.argv[:-1]
    assert check_model(failed, protocol=CLAUDE, allowed_models={"other"}).verdict == "unknown"
    verdict = check_model(delivered, protocol=CLAUDE, allowed_models={"small-v1"})
    assert verdict.verdict == ("match" if retain else "unknown")
    with Run(records, tmp_path) as run:
        replay = run.call(request)
        assert replay.reused and replay.launches == result.launches
        verdict = check_model(replay.launches[-1], protocol=CLAUDE, allowed_models={"other"})
        assert verdict.verdict == ("mismatch" if retain else "unknown")
        assert replay.status == "delivered" and replay.outputs["answer"] == "inspectable"
    assert read_run(records).calls[0].launches == result.launches
