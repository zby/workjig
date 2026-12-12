"""Run with uv run python examples/worker_selection.py. No harness or credentials."""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from workjig import CommandWorker, Request, Run, check_model, read_run

# A deterministic stand-in for a CLI that reports the model behind an alias.
SCRIPT = """
import json, sys
from pathlib import Path
alias, model, directory = sys.argv[1:]
(Path(directory) / 'answer.txt').write_text('draft from ' + alias, encoding='utf-8')
print(json.dumps({'type': 'assistant', 'message': {'model': model}}))
print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False}))
"""


def simulated(alias: str, model: str) -> CommandWorker:
    return CommandWorker(
        argv=(sys.executable, "-c", SCRIPT, alias, model, "{output_dir}"),
        output_protocol="claude-stream-json",
    )


def demonstrate(root: Path) -> None:
    workers = {"light": simulated("fast", "small-v1"), "main": simulated("deep", "large-v1")}
    workers["discovery"] = workers["light"]
    records = root / "records"

    def request(role: str) -> Request:
        return Request("draft", "Write a draft", {}, ("answer.txt",), worker=workers[role])

    with Run(records, root) as run:
        try:
            run.call(request("missing"))
        except KeyError:
            assert not read_run(records).calls
            print("Unknown role: no launch")
        first = run.call(request("light"))
        assert first.status == "delivered"
        verdict = check_model(
            first.launches[-1],
            protocol=workers["light"].output_protocol,
            allowed_models={"small-v1", "small-v2"},
        )
        print("First delivery:", verdict.verdict)

    with Run(records, root) as run:
        replay = run.call(request("discovery"))
        assert replay.reused and replay.launches == first.launches
        stricter = check_model(
            replay.launches[-1],
            protocol=workers["discovery"].output_protocol,
            allowed_models={"small-v2"},
        )
        if stricter.verdict != "match":
            print("Replay withheld:", stricter.verdict, "- retained:", replay.outputs["answer.txt"])

        # A separate, explicitly chosen job, not an automatic retry.
        other = run.call(request("main"))
        assert other.status == "delivered" and not other.reused
        assert other.request_hash != first.request_hash
        print("Different worker:", other.outputs["answer.txt"])


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    with TemporaryDirectory() as directory:
        demonstrate(Path(directory))
