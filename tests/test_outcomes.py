"""Direct stream classification plus focused real-subprocess integration tests."""

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from workjig import CommandWorker, RecordError, Request, RetryPolicy, Run
from workjig.adapters import agy_worker, claude_worker, codex_worker, pi_worker
from workjig.outcomes import terminal_failure

CAPTURES = Path(__file__).resolve().parents[1] / "adr/evidence/terminal-failures/captures"
PROTOCOLS = {"codex": "codex-json", "claude": "claude-stream-json", "pi": "pi-json"}
CASES = [
    f"{harness}-{scenario}"
    for harness in PROTOCOLS
    for scenario in ("success", "quota", "recover", "auth")
] + ["codex-exhausted", "pi-exhausted", "claude-billing"]

WORKER = """\
import subprocess, sys, time
from pathlib import Path
inputs, outputs, problem = map(Path, sys.argv[1:4])
with Path('starts').open('a') as log: log.write('start\\n')
(outputs / 'answer.txt').write_text('candidate')
if (inputs / 'problem.txt').exists():
    problem.write_text((inputs / 'problem.txt').read_text())
sys.stdout.buffer.write((inputs / 'stream.txt').read_bytes())
sys.stdout.flush()
sys.stderr.buffer.write((inputs / 'stderr.txt').read_bytes())
if sys.argv[5] == 'timeout': time.sleep(30)
if sys.argv[5] == 'linger':
    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
sys.exit(int(sys.argv[4]))
"""


def request(protocol, stream, *, code=0, behavior="exit", problem=None):
    inputs = {"stream.txt": stream, "stderr.txt": "Quoted content: usage limit\n"}
    if problem is not None:
        inputs["problem.txt"] = problem
    return Request(
        "job",
        "Write answer",
        inputs,
        ("answer.txt",),
        CommandWorker(
            (
                sys.executable,
                "-c",
                WORKER,
                "{input_dir}",
                "{output_dir}",
                "{problem_file}",
                str(code),
                behavior,
            ),
            name="descriptive-only",
            output_protocol=protocol,
        ),
        max_launches=2,
        timeout_seconds=0.5,
    )


def check(tmp_path, req, status, **run_options):
    records = tmp_path / "records"
    with Run(records, tmp_path, **run_options) as run:
        result = run.call(req)
    assert result.status == status
    assert dict(result.outputs) == ({"answer.txt": "candidate"} if status == "delivered" else {})
    return result


def expected_status(scenario):
    if scenario in {"success", "recover"}:
        return "delivered"
    return "process_error" if scenario == "auth" else "usage_limit"


@pytest.mark.parametrize("case", CASES)
@pytest.mark.unit
def test_retained_cli_streams_classify(case):
    fixture = CAPTURES / case
    observed = json.loads((fixture / "result.json").read_text())
    expected = expected_status(observed["scenario"])
    assert terminal_failure(PROTOCOLS[observed["harness"]], fixture / "stdout.jsonl") == (
        None if expected == "delivered" else expected
    )


@pytest.mark.parametrize(
    "case,retain_logs",
    [("codex-quota", True), ("claude-recover", False), ("pi-auth", True), ("pi-quota", False)],
)
@pytest.mark.subprocess
def test_adapter_outcomes_retry_and_replay(tmp_path, case, retain_logs):
    fixture = CAPTURES / case
    observed = json.loads((fixture / "result.json").read_text())
    harness = observed["harness"]
    req = request(
        PROTOCOLS[harness], (fixture / "stdout.jsonl").read_text(), code=observed["returncode"]
    )
    factories = {
        "codex": lambda: codex_worker("fixture", sandbox="read-only"),
        "claude": lambda: claude_worker("fixture", allowed_tools=("Read",)),
        "pi": lambda: pi_worker(
            "fixture", provider="fixture", tools=("read",), project_trust="no-approve"
        ),
    }
    # Preserve the factory's actual protocol selection while substituting a
    # deterministic executable. No harness installation is needed by the suite.
    worker = replace(factories[harness](), argv=req.worker.argv, name="renamed-display")
    req = replace(req, worker=worker, retry=RetryPolicy(on=("process_error",)))
    expected = expected_status(observed["scenario"])
    result = check(tmp_path, req, expected, retain_logs=retain_logs)
    assert all(launch.returncode == observed["returncode"] for launch in result.launches)
    # Cover each factory and runtime outcome, including Pi's exit-zero errors.
    # Stream variations are tested directly, without repeating this lifecycle.
    count = 2 if expected == "process_error" else 1
    assert len(result.launches) == count
    assert result.failed_at_launch_limit == (expected == "process_error")
    with Run(tmp_path / "records", tmp_path, retain_logs=not retain_logs) as run:
        replay = run.call(req)
    assert replay.reused
    assert replay.launches == result.launches
    assert replay.status == result.status
    assert dict(replay.outputs) == dict(result.outputs)
    assert (tmp_path / "starts").read_text().splitlines() == ["start"] * count
    for attempt in result.launches:
        for name in ("stdout.log", "stderr.log"):
            assert (Path(attempt.launch_dir) / name).is_file() == retain_logs


@pytest.mark.unit
@pytest.mark.parametrize("value", [None, 0, 1, "false"])
def test_retain_logs_requires_bool(tmp_path, value):
    with pytest.raises(ValueError, match="retain_logs"):
        Run(tmp_path / "records", tmp_path, retain_logs=value)


@pytest.mark.subprocess
def test_start_failure_without_log_retention(tmp_path):
    req = request("codex-json", "")
    worker = replace(req.worker, argv=(str(tmp_path / "missing"),), track_native_session=True)
    result = check(tmp_path, replace(req, worker=worker), "launch_error", retain_logs=False)
    launch = Path(result.launches[0].launch_dir)
    assert not (launch / "stdout.log").exists()
    assert not (launch / "stderr.log").exists()


def jsonl(*records):
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n"


def classify(tmp_path, protocol, stream):
    path = tmp_path / "stdout.jsonl"
    path.write_text(stream, encoding="utf-8")
    return terminal_failure(protocol, path)


CLAUDE_FAILURE = {
    "type": "result",
    "subtype": "success",
    "is_error": True,
    "result": "unrecognized failure",
}
CLAUDE_SUCCESS = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "Quoted usage limit\u2028is ordinary text",
}
PI_ERROR = {
    "type": "message_end",
    "message": {
        "role": "assistant",
        "stopReason": "error",
        "errorMessage": "429: rate limit exceeded",
    },
}
PI_STOP = {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop"}}
SETTLED = {"type": "agent_settled", "aborted": False}
AGY_INIT = {
    "event": "init",
    "conversation_id": "conv-1",
    "init": {"model": "gemini-3.8-flash-low", "permission_mode": "request-review"},
}
AGY_SUCCESS = {
    "event": "result",
    "result": {
        "conversation_id": "conv-1",
        "status": "SUCCESS",
        "response": "Quoted usage limit\u2028is ordinary text",
    },
}
AGY_QUOTA = {
    "event": "result",
    "result": {
        "conversation_id": "conv-1",
        "status": "ERROR",
        "error": "HTTP 429: quota exceeded",
        "finished_reason": "error",
    },
}
AGY_ERROR = {
    "event": "result",
    "result": {
        "conversation_id": "",
        "status": "ERROR",
        "error": "invalid model selection",
        "finished_reason": "error",
    },
}


@pytest.mark.parametrize(
    "protocol,records,expected",
    [
        ("codex-json", [{"type": "error", "message": "usage limit"}], "process_error"),
        (
            "codex-json",
            [{"type": "turn.failed", "error": {"message": "Usage limit reached"}}],
            "usage_limit",
        ),
        ("codex-json", [{"type": "turn.completed"}, {"type": "turn.started"}], "process_error"),
        ("codex-json", [{"type": "turn.failed", "error": []}], "process_error"),
        (
            "claude-stream-json",
            [{"type": "system", "subtype": "api_retry", "error": "rate_limit"}, CLAUDE_FAILURE],
            "process_error",
        ),
        (
            "claude-stream-json",
            [
                {"type": "assistant", "parent_tool_use_id": "nested", "error": "rate_limit"},
                CLAUDE_FAILURE,
            ],
            "process_error",
        ),
        (
            "claude-stream-json",
            [{"type": "assistant", "agent_id": "nested", "error": "rate_limit"}, CLAUDE_FAILURE],
            "process_error",
        ),
        (
            "claude-stream-json",
            [{"type": "assistant", "error": "rate_limit"}, {"type": "assistant"}, CLAUDE_FAILURE],
            "process_error",
        ),
        (
            "claude-stream-json",
            [{"type": "assistant", "error": "rate_limit"}, CLAUDE_SUCCESS],
            "delivered",
        ),
        (
            "claude-stream-json",
            [CLAUDE_SUCCESS, {**CLAUDE_FAILURE, "parent_tool_use_id": "nested"}],
            "delivered",
        ),
        (
            "claude-stream-json",
            [
                {
                    "type": "result",
                    "subtype": "error_max_budget_usd",
                    "is_error": True,
                    "errors": ["usage limit"],
                }
            ],
            "process_error",
        ),
        (
            "claude-stream-json",
            [
                {
                    "type": "rate_limit_event",
                    "rate_limit_info": {"status": "rejected", "errorCode": "credits_required"},
                },
                CLAUDE_SUCCESS,
            ],
            "delivered",
        ),
        ("claude-stream-json", [{**CLAUDE_FAILURE, "api_error_status": 429}], "usage_limit"),
        ("claude-stream-json", [{**CLAUDE_FAILURE, "is_error": "false"}], "process_error"),
        ("claude-stream-json", [{**CLAUDE_FAILURE, "subtype": "unknown"}], "process_error"),
        ("pi-json", [PI_ERROR, {"type": "agent_end", "willRetry": False}], "process_error"),
        ("pi-json", [PI_ERROR, {"type": "auto_retry_start"}, SETTLED], "process_error"),
        (
            "pi-json",
            [PI_ERROR, {"type": "message_start", "message": {"role": "assistant"}}, SETTLED],
            "process_error",
        ),
        ("pi-json", [PI_ERROR, {**SETTLED, "aborted": True}], "process_error"),
        ("pi-json", [PI_STOP, {**SETTLED, "aborted": "false"}], "process_error"),
        (
            "pi-json",
            [
                {"type": "tool_execution_end", "isError": True, "result": "usage limit"},
                PI_STOP,
                SETTLED,
            ],
            "delivered",
        ),
        ("pi-json", [PI_STOP, SETTLED, {"type": "agent_start"}], "process_error"),
        (
            "agy-stream-json",
            [
                AGY_INIT,
                {
                    "event": "step_update",
                    "step_update": {
                        "step_type": "tool",
                        "tool_info": {"output": "Quoted usage limit"},
                    },
                },
                AGY_SUCCESS,
            ],
            "delivered",
        ),
        ("agy-stream-json", [AGY_INIT, AGY_QUOTA], "usage_limit"),
        ("agy-stream-json", [AGY_ERROR], "process_error"),
        (
            "agy-stream-json",
            [{"event": "result", "result": {"status": "ERROR", "error": []}}],
            "process_error",
        ),
        (
            "agy-stream-json",
            [
                {
                    "event": "result",
                    "result": {"status": "SUCCESS", "finished_reason": "print_timeout"},
                }
            ],
            "process_error",
        ),
        (
            "agy-stream-json",
            [{"event": "result", "result": {"status": "SUCCESS", "error": "unexpected"}}],
            "process_error",
        ),
        ("agy-stream-json", [{"event": "result", "result": []}], "process_error"),
        ("agy-stream-json", [AGY_INIT], "process_error"),
        (
            "agy-stream-json",
            [AGY_SUCCESS, {"event": "step_update", "step_update": {"step_index": 2}}],
            "process_error",
        ),
        ("agy-stream-json", [AGY_QUOTA, AGY_SUCCESS], "delivered"),
    ],
)
@pytest.mark.unit
def test_terminal_selection_and_scoping(tmp_path, protocol, records, expected):
    assert classify(tmp_path, protocol, jsonl(*records)) == (
        None if expected == "delivered" else expected
    )


# Framing/JSON validation is shared by all protocols: representative inputs
# suffice here rather than a protocol-by-malformation cross-product.
@pytest.mark.parametrize("stream", ["", "[]\n", '{"type":[]}\n', '{"type":'])
@pytest.mark.unit
def test_missing_or_malformed_completion(tmp_path, stream):
    assert classify(tmp_path, "codex-json", stream) == "process_error"


@pytest.mark.parametrize("first,message", [(PI_STOP, []), (PI_ERROR, {})])
@pytest.mark.unit
def test_malformed_pi_message_cannot_preserve_prior_outcome(tmp_path, first, message):
    stream = jsonl(first, {"type": "message_end", "message": message}, SETTLED)
    assert classify(tmp_path, "pi-json", stream) == "process_error"


@pytest.mark.unit
def test_invalid_json_constant_cannot_establish_completion(tmp_path):
    stream = '{"type":"turn.completed","usage":NaN}\n'
    assert classify(tmp_path, "codex-json", stream) == "process_error"


@pytest.mark.unit
def test_malformed_line_cannot_adopt_quota_event(tmp_path):
    stream = (CAPTURES / "codex-quota" / "stdout.jsonl").read_text()
    assert classify(tmp_path, "codex-json", stream + "broken\n") == "process_error"


@pytest.mark.unit
def test_agy_rejects_missing_event_discriminator_and_trailing_corruption(tmp_path):
    assert classify(tmp_path, "agy-stream-json", jsonl({"type": "result"})) == "process_error"
    assert classify(tmp_path, "agy-stream-json", jsonl(AGY_QUOTA) + "broken\n") == "process_error"


@pytest.mark.parametrize(
    "records,code,expected,launches",
    [
        ([AGY_INIT, AGY_SUCCESS], 0, "delivered", 1),
        ([AGY_INIT, AGY_QUOTA], 1, "usage_limit", 1),
        ([AGY_ERROR], 1, "process_error", 2),
    ],
)
@pytest.mark.subprocess
def test_agy_adapter_outcomes_retry_and_replay(tmp_path, records, code, expected, launches):
    req = request("agy-stream-json", jsonl(*records), code=code)
    worker = replace(agy_worker("fixture"), argv=req.worker.argv, name="renamed-display")
    req = replace(req, worker=worker, retry=RetryPolicy(on=("process_error",)))
    result = check(tmp_path, req, expected)
    assert len(result.launches) == launches
    assert result.failed_at_launch_limit == (expected == "process_error")
    with Run(tmp_path / "records", tmp_path) as run:
        replay = run.call(req)
    assert replay.reused
    assert replay.launches == result.launches
    assert replay.status == result.status
    assert dict(replay.outputs) == dict(result.outputs)
    assert (tmp_path / "starts").read_text().splitlines() == ["start"] * launches


@pytest.mark.parametrize("behavior,expected", [("timeout", "timeout"), ("linger", "usage_limit")])
@pytest.mark.subprocess
def test_terminal_quota_precedence(tmp_path, behavior, expected):
    stream = jsonl(PI_ERROR, SETTLED)
    result = check(tmp_path, request("pi-json", stream, behavior=behavior), expected)
    # A timeout during startup would not exercise precedence over a quota event.
    assert (Path(result.launches[0].launch_dir) / "stdout.log").read_text() == stream


@pytest.mark.subprocess
def test_structured_worker_stop_overrides_unknown_harness_stream(tmp_path):
    check(
        tmp_path,
        request(
            "pi-json",
            "broken",
            problem=json.dumps({"kind": "usage_limit", "message": "operator action needed"}),
        ),
        "usage_limit",
    )


@pytest.mark.subprocess
def test_success_event_does_not_override_failed_exit(tmp_path):
    check(tmp_path, request("claude-stream-json", jsonl(CLAUDE_SUCCESS), code=7), "process_error")


@pytest.mark.subprocess
def test_display_name_does_not_select_protocol(tmp_path):
    req = request(None, jsonl(PI_ERROR, SETTLED))
    check(tmp_path, replace(req, worker=replace(req.worker, name="pi")), "delivered")


@pytest.mark.parametrize("value", ["unknown", []])
@pytest.mark.unit
def test_invalid_protocol_rejected(value):
    with pytest.raises(ValueError, match="output protocol"):
        CommandWorker(("worker",), output_protocol=value)


@pytest.mark.subprocess
def test_output_protocol_is_declared_identity(tmp_path):
    req = request(None, jsonl(PI_ERROR, SETTLED))
    with Run(tmp_path / "records", tmp_path) as run:
        first = run.call(req)
        second = run.call(replace(req, worker=replace(req.worker, output_protocol="pi-json")))
    assert first.status == "delivered" and second.status == "usage_limit"
    assert first.request_hash != second.request_hash
    assert first.launches[0].launch_id != second.launches[0].launch_id
    state = json.loads((tmp_path / "records/run.json").read_text())
    entries = state["calls"]["job"]
    assert entries[first.request_hash]["request"]["worker"]["output_protocol"] is None
    assert entries[second.request_hash]["request"]["worker"]["output_protocol"] == "pi-json"
    with Run(tmp_path / "records", tmp_path) as run:
        assert run.call(req).reused
        assert run.call(replace(req, worker=replace(req.worker, output_protocol="pi-json"))).reused


@pytest.mark.subprocess
def test_committed_outcome_is_not_reclassified(tmp_path):
    req = request(None, "usage limit", code=7)
    records = tmp_path / "records"
    with Run(records, tmp_path) as run:
        first = run.call(req)
    path = records / "run.json"
    state = json.loads(path.read_text())
    entry = state["calls"][req.call_id][first.request_hash]
    assert entry["request"]["worker"]["output_protocol"] is None
    # A committed outcome replays without running today's log classifier again.
    entry["attempts"][0]["status"] = "usage_limit"
    path.write_text(json.dumps(state))
    original = path.read_bytes()
    with Run(records, tmp_path) as run:
        replay = run.call(req)
    assert replay.reused and replay.status == "usage_limit"
    assert len(replay.launches) == 1
    assert path.read_bytes() == original
    assert (tmp_path / "starts").read_text().splitlines() == ["start"]


@pytest.mark.subprocess
def test_corrupt_persisted_protocol_raises_record_error(tmp_path):
    req = request("pi-json", jsonl(PI_STOP, SETTLED))
    with Run(tmp_path / "records", tmp_path) as run:
        result = run.call(req)
    path = tmp_path / "records/run.json"
    state = json.loads(path.read_text())
    state["calls"][req.call_id][result.request_hash]["request"]["worker"]["output_protocol"] = []
    path.write_text(json.dumps(state))
    with pytest.raises(RecordError):
        with Run(path.parent, tmp_path):
            pytest.fail("corrupt protocol was loaded")
