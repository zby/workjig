"""Workflow acceptance evidence, independent of launch settlement and retry policy."""

from collections.abc import Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypeGuard

from .models import LaunchRecord, LaunchStatus, OutputProtocol, launch_files_under
from .outcomes import terminal_failure

_Verdict = Literal["match", "mismatch", "unknown"]


@dataclass(frozen=True)
class ModelVerdict:
    """Exact execution identifiers and the stdout fields that reported them."""

    verdict: _Verdict
    observed_models: frozenset[str]
    sources: frozenset[str]


def _identifier(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip()) and value != "<synthetic>"


@dataclass
class _Observations:
    models: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    complete: bool = True
    answering: bool = False
    result_seen: bool = False

    def add(self, value: object, source: str) -> None:
        if _identifier(value):
            self.models.add(value)
            self.sources.add(source)
        else:
            self.complete = False

    def claude(self, record: dict[str, object]) -> None:
        top_level = record.get("parent_tool_use_id") is None and record.get("agent_id") is None
        if top_level and record["type"] == "result":
            if self.result_seen:
                self.complete = False
            self.result_seen = True
        if record["type"] == "assistant":
            message = record.get("message")
            if (
                not isinstance(message, dict)
                or message.get("role", "assistant") != "assistant"
                or record.get("error")
                or record.get("is_api_error_message")
            ):
                self.complete = False
                return
            self.add(message.get("model"), "assistant.message.model")
            if top_level:
                self.answering = True
        elif record["type"] == "result" and "modelUsage" in record:
            usage = record["modelUsage"]
            if not isinstance(usage, dict):
                self.complete = False
                return
            for model, details in usage.items():
                if not isinstance(details, dict):
                    self.complete = False
                    continue
                self.add(model, "result.modelUsage")
                if "canonicalModel" in details:
                    self.add(details["canonicalModel"], "result.modelUsage.canonicalModel")

    def pi(self, record: dict[str, object]) -> None:
        if record["type"] != "message_end":
            return
        message = record.get("message")
        if isinstance(message, dict) and message.get("role") == "assistant":
            # Pi can emit an empty provider error before an automatic retry.
            # Partial responses and any reported execution ID still count.
            if (
                message.get("stopReason") == "error"
                and message.get("content") == []
                and "responseModel" not in message
            ):
                return
            self.add(message.get("responseModel"), "message_end.message.responseModel")
            self.answering = message.get("stopReason") == "stop"


def check_model(
    launch: LaunchRecord, *, protocol: OutputProtocol | None, allowed_models: Set[str]
) -> ModelVerdict:
    """Check one delivery against a nonempty set of exact IDs, without starting work.

    Require known retention and protected logs for this physical launch:
    the record cannot distinguish a capture from a file placed at its path.
    Supply the answering worker's output_protocol. Only a match establishes
    acceptance under this policy. Missing or ambiguous logs cannot establish it.
    """
    if (
        not isinstance(allowed_models, Set)
        or not allowed_models
        or not all(_identifier(model) for model in allowed_models)
    ):
        raise ValueError("allowed_models must be a nonempty set of model identifiers")

    unknown = ModelVerdict("unknown", frozenset(), frozenset())
    if launch.status != LaunchStatus.DELIVERED or protocol not in ("claude-stream-json", "pi-json"):
        return unknown

    seen = _Observations()
    observe = seen.pi if protocol == "pi-json" else seen.claude
    stdout = launch_files_under(Path(launch.launch_dir)).stdout
    if terminal_failure(protocol, stdout, observe=observe) is not None:
        return unknown

    verdict: _Verdict = "unknown"
    if seen.models - allowed_models:
        verdict = "mismatch"
    elif seen.complete and seen.answering:
        verdict = "match"
    return ModelVerdict(verdict, frozenset(seen.models), frozenset(seen.sources))
