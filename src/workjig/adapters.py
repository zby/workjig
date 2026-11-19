"""Version-scoped command templates and evidence extraction for headless CLIs.

Factories construct commands and declare their output protocols. They do not
authenticate, launch models, or claim that a requested model was the one served.
"""

from __future__ import annotations

import json
from typing import Literal

from .models import CommandWorker


def _required_text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value or any(char in value for char in "\x00{}\r\n"):
        raise ValueError(f"{name} must be nonempty text without control or template characters")
    return value


def _tool_list(tools: tuple[str, ...]) -> str:
    if not tools or not all(
        isinstance(tool, str) and tool and not any(char in tool for char in ",\x00{}\r\n")
        for tool in tools
    ):
        raise ValueError("tools must be a nonempty tuple of names without commas")
    return ",".join(tools)


_PROMPT_POINTER = "Read the complete task and file paths in `{prompt}`, then perform that task."


def codex_worker(
    model: str,
    *,
    sandbox: Literal["read-only", "workspace-write", "danger-full-access"],
    effort: str | None = None,
    track_native_session: bool = False,
) -> CommandWorker:
    """Construct a Codex 0.162.1 noninteractive worker.

    The caller chooses the sandbox. ``approval_policy=never`` denies requests
    that require interactive approval; it does not replace host isolation.
    """
    _required_text(model, "model")
    if sandbox not in {"read-only", "workspace-write", "danger-full-access"}:
        raise ValueError("unsupported Codex sandbox")
    argv = [
        "codex",
        "exec",
        "--json",
        "--skip-git-repo-check",
        "-C",
        "{workdir}",
        "-m",
        model,
        "-s",
        sandbox,
        "-c",
        "approval_policy=never",
    ]
    if effort is not None:
        _required_text(effort, "effort")
        argv.extend(("-c", f"model_reasoning_effort={effort}"))
    argv.append(_PROMPT_POINTER)
    return CommandWorker(
        argv=tuple(argv),
        name="codex",
        output_protocol="codex-json",
        track_native_session=track_native_session,
    )


def claude_worker(
    model: str,
    *,
    allowed_tools: tuple[str, ...],
    disallowed_tools: tuple[str, ...] | None = None,
    permission_mode: Literal["dontAsk", "acceptEdits"] = "dontAsk",
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None,
    track_native_session: bool = False,
) -> CommandWorker:
    """Construct a Claude Code 2.1.303 one-shot worker.

    The caller selects an explicit tool allowlist and may add deny rules, which
    Claude Code applies ahead of allow rules from any source, including project
    settings. Unanswered permission requests are denied; normal settings and
    instruction loading remain active.
    """
    _required_text(model, "model")
    if permission_mode not in {"dontAsk", "acceptEdits"}:
        raise ValueError("unsupported Claude permission mode")
    if effort is not None and effort not in {"low", "medium", "high", "xhigh", "max"}:
        raise ValueError("unsupported Claude effort")
    argv = [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        model,
    ]
    if effort is not None:
        argv.extend(("--effort", effort))
    argv.extend(
        (
            "--permission-mode",
            permission_mode,
            "--permission-prompts",
            "none",
            # The = form keeps these variadic options from consuming the prompt.
            f"--allowedTools={_tool_list(allowed_tools)}",
        )
    )
    if disallowed_tools is not None:
        argv.append(f"--disallowedTools={_tool_list(disallowed_tools)}")
    argv.append(_PROMPT_POINTER)
    return CommandWorker(
        argv=tuple(argv),
        name="claude",
        output_protocol="claude-stream-json",
        track_native_session=track_native_session,
    )


def pi_worker(
    model: str,
    *,
    provider: str,
    tools: tuple[str, ...],
    project_trust: Literal["approve", "no-approve"],
    track_native_session: bool = False,
) -> CommandWorker:
    """Construct a Pi 1.3.0 one-shot worker.

    Project trust only controls project resource loading. Pi has no built-in
    sandbox or per-tool approval; the caller supplies process isolation.
    """
    _required_text(model, "model")
    _required_text(provider, "provider")
    if project_trust not in {"approve", "no-approve"}:
        raise ValueError("project_trust must be approve or no-approve")
    return CommandWorker(
        argv=(
            "pi",
            "--mode",
            "json",
            "--provider",
            provider,
            "--model",
            model,
            "--tools",
            _tool_list(tools),
            f"--{project_trust}",
            *(("--session-dir", "{launch_dir}") if not track_native_session else ()),
            _PROMPT_POINTER,
        ),
        name="pi",
        output_protocol="pi-json",
        track_native_session=track_native_session,
    )


def agy_worker(
    model: str,
    *,
    mode: Literal["accept-edits", "auto", "plan"] | None = None,
    sandbox: bool = True,
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None,
    track_native_session: bool = False,
) -> CommandWorker:
    """Construct an Antigravity CLI (agy 1.5.12) one-shot worker.

    When ``mode`` is omitted, ``agy`` uses its default headless mode, which
    auto-approves sandboxed commands when ``sandbox=True`` and denies actions
    that require interactive approval. ``--dangerously-skip-permissions`` is
    not set; the caller remains responsible for host isolation and record-path
    access.
    """
    _required_text(model, "model")
    if mode is not None and mode not in {"accept-edits", "auto", "plan"}:
        raise ValueError("unsupported agy mode")
    if type(sandbox) is not bool:
        raise ValueError("sandbox must be a boolean")
    if effort is not None and effort not in {"low", "medium", "high", "xhigh", "max"}:
        raise ValueError("unsupported agy effort")
    argv = [
        "agy",
        "--output-format",
        "stream-json",
        "--model",
        model,
        "--disable-slash-commands",
    ]
    if mode is not None:
        argv.extend(("--mode", mode))
    if sandbox:
        argv.append("--sandbox")
    if effort is not None:
        argv.extend(("--effort", effort))
    argv.extend(("-p", _PROMPT_POINTER))
    return CommandWorker(
        argv=tuple(argv),
        name="agy",
        output_protocol="agy-stream-json",
        track_native_session=track_native_session,
    )


def parse_evidence(
    harness: Literal["codex", "claude", "pi", "agy"], stdout: str
) -> dict[str, object]:
    """Extract documented fields from retained JSONL without guessing identity.

    Raw stdout remains authoritative evidence. Parsing a partial stream yields
    only fields actually present; callers retain parse_errors for diagnosis.
    """
    if harness not in _EVIDENCE:
        raise ValueError("unknown harness")
    records: list[dict[str, object]] = []
    parse_errors = 0
    # JSONL is LF-delimited. Unicode paragraph separators can occur in strings.
    for line in stdout.split("\n"):
        line = line.removesuffix("\r")
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            parse_errors += 1
            continue
        if isinstance(value, dict):
            records.append(value)
        else:
            parse_errors += 1

    evidence: dict[str, object] = {
        "harness": harness,
        "records": len(records),
        "parse_errors": parse_errors,
    }
    _EVIDENCE[harness](records, evidence)
    return evidence


def _codex_evidence(records: list[dict[str, object]], evidence: dict[str, object]) -> None:
    error_events = 0
    for record in records:
        if record.get("type") == "thread.started" and isinstance(record.get("thread_id"), str):
            evidence["session_id"] = record["thread_id"]
        if record.get("type") in {"turn.completed", "turn.failed"}:
            evidence["turn_outcome"] = record["type"]
        if record.get("type") == "error":
            error_events += 1
    if error_events:
        evidence["error_event_count"] = error_events


def _claude_evidence(records: list[dict[str, object]], evidence: dict[str, object]) -> None:
    retry_errors: list[str] = []
    for record in records:
        if record.get("type") == "system" and record.get("subtype") == "api_retry":
            if isinstance(record.get("error"), str):
                retry_errors.append(record["error"])
        if record.get("type") == "assistant":
            message = record.get("message")
            if isinstance(message, dict) and isinstance(message.get("model"), str):
                evidence["reported_model"] = message["model"]
        if record.get("type") == "result":
            evidence["last_result_subtype"] = record.get("subtype")
            if isinstance(record.get("modelUsage"), dict):
                evidence["model_usage"] = record["modelUsage"]
            if isinstance(record.get("session_id"), str):
                evidence["session_id"] = record["session_id"]
            if isinstance(record.get("is_error"), bool):
                evidence["is_error"] = record["is_error"]
    if retry_errors:
        evidence["retry_error_categories"] = retry_errors


def _agy_evidence(records: list[dict[str, object]], evidence: dict[str, object]) -> None:
    for record in records:
        event = record.get("event")
        if event == "init":
            cid = record.get("conversation_id")
            if isinstance(cid, str) and cid:
                evidence["session_id"] = cid
            init = record.get("init")
            if isinstance(init, dict):
                if isinstance(init.get("model"), str) and init["model"]:
                    evidence["reported_model"] = init["model"]
                if isinstance(init.get("permission_mode"), str) and init["permission_mode"]:
                    evidence["permission_mode"] = init["permission_mode"]
        if event == "result":
            result = record.get("result")
            if isinstance(result, dict):
                cid = result.get("conversation_id")
                if isinstance(cid, str) and cid:
                    evidence["session_id"] = cid
                if isinstance(result.get("status"), str) and result["status"]:
                    evidence["result_status"] = result["status"]
                if isinstance(result.get("finished_reason"), str) and result["finished_reason"]:
                    evidence["finished_reason"] = result["finished_reason"]
                if isinstance(result.get("error"), str) and result["error"]:
                    evidence["error_message"] = result["error"]
                if isinstance(result.get("usage"), dict):
                    evidence["usage"] = result["usage"]
                denied = result.get("denied_actions")
                if isinstance(denied, list) and denied:
                    evidence["denied_actions"] = denied


def _pi_evidence(records: list[dict[str, object]], evidence: dict[str, object]) -> None:
    for record in records:
        if record.get("type") == "session" and isinstance(record.get("id"), str):
            evidence["session_id"] = record["id"]
        if record.get("type") == "message_end":
            message = record.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                for source, target in (
                    ("provider", "provider"),
                    ("model", "reported_model"),
                    ("responseModel", "served_model"),
                    ("responseId", "response_id"),
                    ("stopReason", "stop_reason"),
                    ("errorMessage", "error_message"),
                ):
                    if isinstance(message.get(source), str):
                        evidence[target] = message[source]
        if record.get("type") == "agent_settled" and isinstance(record.get("aborted"), bool):
            evidence["settled_aborted"] = record["aborted"]


# Keyed by harness name: adds the documented fields found in the records.
_EVIDENCE = {
    "codex": _codex_evidence,
    "claude": _claude_evidence,
    "pi": _pi_evidence,
    "agy": _agy_evidence,
}
