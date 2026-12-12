# 010 — Check model evidence on the answering launch

Status: accepted
Decision date: 2026-12-12

## Context

A workflow can select a worker by role yet still need to withhold an answer
if the harness used a different model. A requested alias, a session locator
and an identifier reported for a response are different kinds of evidence.
The workflow may also change its acceptance policy after delivery.

## Decision

Resolve roles by ordinary mapping lookup before constructing the request.
The concrete worker is already work material ([ADR 003](003-separate-execution-controls-from-work-identity.md));
a registry would add no guarantee. Do not store roles or acceptance policy.

Check the delivered physical launch on demand, passing the worker's protocol
explicitly. Read retained stdout once, using the existing terminal selectors
and inspecting model fields across the stream. A summary containing only the
last assistant ID could conceal mixed use. A positive verdict needs evidence
for the answer and an exact allowlist match for all observed execution IDs.
An identified disallowed model rules out acceptance; insufficient evidence
cannot establish a match. No verdict modifies settlement or starts work.

## Evidence and limits

The [Claude local-provider capture](evidence/terminal-failures/captures/claude-success/stdout.jsonl)
shows different usage key and canonical identifiers. Check both without
inferring equivalence. The [harness evidence](../docs/harness-evidence.md)
distinguishes Pi's optional served-model field `responseModel` from `model`;
the recorded Pi live probe did not establish a separate served model.
Deterministic tests exercise positive Pi evidence, not live routing.

No verified response-model field is established here for Codex or Antigravity.
A native locator is not evidence of execution and resolving one can itself
start a helper ([ADR 008](008-resolve-native-sessions-on-demand.md)). Do not
implicitly resolve sessions. Revisit when a documented field or bounded probe
binds a reliable model report to a specific response. A minimal probe is one
tracked file-producing launch per unsupported CLI, comparing its response
events and corresponding native transcript against the requested setting.

An empty Pi provider error with no response model can precede a successful
[automatic retry](evidence/terminal-failures/captures/pi-recover/stdout.jsonl).
It supplies no answer. Count partial responses and reported models even on errors.

This trusts the CLI and requires a protected log retained at its original path;
it does not attest to backend routing. The launch record does not identify
retention. With retention off, a file placed at that path is not a capture,
but is indistinguishable to this check. Callers must establish retention for
the original launch, not merely the current run. Missing logs can prevent acceptance on replay,
without invalidating delivery. See [usage](../docs/usage.md#select-a-worker-and-check-the-answering-model).
