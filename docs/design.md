# Execution contract

Workjig runs caller-written Python workflows through subprocess
workers. It does not schedule a declarative graph or ask an agent to advance
a step program. Calls return delivered files and execution evidence; the
workflow decides whether their contents are acceptable and what to do next.

See [design rationale](design-rationale.md) for the reasons behind these
boundaries, accepted tradeoffs and conditions for revisiting them.

## Purpose

The primary use case is the runtime foundation for Commonplace's workflow
engine. Maintaining Workjig as a separate package gives agents a focused
codebase and an explicit execution contract, with the aim of improving package
quality. Commonplace's needs guide priorities while its workflow and domain
policy remain in Commonplace.

Independent maintenance requires that Workjig can be used and tested without
Commonplace. That boundary also permits reuse in other projects; speculative
generality is not a goal.

## Boundaries

The caller supplies an existing working directory, task inputs, output names,
worker configuration and limits. The runtime creates separate launch files,
collects results, bounds launches and retains records. It needs neither Git
nor Commonplace.

The caller owns environment preparation, sandbox permissions, credentials,
external effects and domain validation. A fresh output directory is not a
sandbox. A retained result is not evidence that the environment is unchanged
or that the output passed a current check.

## Identity and persistence

A run owns its record directory under an exclusive controller lock. Within a
run, the caller gives each logical call a stable identity. Reuse also requires
matching declared work material: task, inputs, required and optional outputs,
and worker configuration. Timeout, total launch ceiling, and retry policy are
execution controls, excluded from identity. Changing them replays delivered
results and affects only future launches. Two independent calls with identical
prompts have different identities. Changes to supplied content must not reuse
the earlier result.

Every physical launch receives a fresh directory and its own prompt, inputs
and output paths. Named inputs are written as UTF-8 and delivered outputs
are decoded as UTF-8, without translating line endings in either direction.
Encoding a newly collected output as UTF-8 reproduces the bytes collected,
not necessarily the current contents of its launch file.
Files left by a failed launch are evidence of that launch;
they cannot become another launch's result. The runtime records returned
content with the invocation that produced it. Model or session identity that
the harness does not establish remains unknown.

Optional native-session tracking is per physical launch, not per logical call.
An assigned session ID is not proof that a worker started. A known ID is not
proof that a readable or complete transcript exists. Workjig retains a compact
locator, never copies a native transcript, and never uses it to settle or
recover a launch. The controller records the observed Codex thread ID.
A run view can resolve a native transcript on request. An external metadata
lookup happens only during explicit resolution and cannot affect settlement.
See [ADR 006](../adr/006-locate-native-sessions.md) and
[ADR 008](../adr/008-resolve-native-sessions-on-demand.md).

The run manifest names immutable, run-local payloads for declared task, named
inputs and delivered outputs. A SHA-256 reference identifies the exact UTF-8
bytes, not a call or an approval. Payloads are durable before their references
are committed. An unreferenced payload cannot establish delivery or authorize
work; missing or damaged referenced bytes are record errors. Worker-facing files
are independent materializations, not links to the payloads. See [ADR 007](../adr/007-normalize-call-payloads.md).

All worker-written launch files live under `writable/`: declared outputs in
`writable/outputs/`, problem reports at `writable/problem.json`, and optional
worker evidence at `writable/<evidence_file>` (default `writable/evidence.json`).
A caller can grant write access to `writable/` alone while keeping `prompt.txt`,
`inputs/`, captured `stdout.log`/`stderr.log`, and `native-session.json` at
the launch root outside that grant. `writable/outputs/` starts empty and holds
only declared outputs, so a task can still deliver its own `problem.json` or
`evidence.json`. See [ADR 009](../adr/009-group-worker-written-results.md).

Raw launch stdout and stderr are retained by default. Disabling their retention
applies only to new launches; it does not disable live protocol evidence,
change the terminal classification or alter work identity.

Only complete, atomically committed result records are reusable. Workflow
acceptance is separate: a resumed workflow reruns its checks against the
intended input snapshot. It must not use changing sibling output state as an
implicit input to a parallel check.

Worker roles are caller-side lookups, not separate identity material. A workflow
may check the answering launch's reported model IDs against an exact allowlist
on delivery and replay. A mismatch or insufficient evidence can block acceptance,
never delivery, and cannot authorize a retry. See [ADR 010](../adr/010-check-answering-model.md).

A call's history exists only together with its first launch reservation; a
record holding a call with no launches is rejected. Committed records can also
be read without the lock, as a validated snapshot that may already be stale.
Reading never changes a run, and recovery still requires the controller. See
[ADR 005](../adr/005-read-run-records-through-a-lock-free-view.md).

Resume is an exceptional recovery path, not a way to carry runs across
incompatible changes. Reuse assumes workflow and runtime code compatible with
the recorded run and a compatible surrounding environment. A code change is
compatible when replayed calls keep their identities and the meaning of their
delivered results, and the runtime still accepts the run record. Changing
execution controls or adding later calls is compatible by design. After an
incompatible change, start a fresh run directory and rerun the whole workflow.
Run migration is out of scope, not a deferred compatibility feature. The caller
is responsible for deciding whether reuse is appropriate; Workjig rejects
unsupported record formats but does not detect other incompatible changes.
A fresh run does not undo earlier external effects.

## Budgets and interruption

A durable reservation precedes each process start and spends one launch
allowance. A reservation can therefore count a process that did not actually
start if the controller stopped between reservation and launch. This is a
conservative budget, not an exact process census. Retrying cannot reset spent
allowances by restarting the controller. The caller may explicitly raise the
total ceiling to permit more launches; all prior reservations remain spent.
Current retry selection and backoff apply to the latest recorded failure.
A lower ceiling does not invalidate history. Each reservation records its
effective timeout, ceiling, retry policy, and any approved usage-stop ID.

An unfinished reservation makes prior execution uncertain. Automatic resume
must stop until the operator establishes that the old worker is no longer
running and explicitly acknowledges that uncertainty. A PID alone is not
sufficient evidence: it may have been reused. Recovery does not refund the
reservation or adopt unrecorded output files.

Handled timeouts terminate the owned process group, including children whose
leader has already exited. Cleanup sends SIGTERM and gives the group up to
0.25 seconds to exit, reaping the leader while checking for remaining members,
then sends SIGKILL if needed. A child outliving a normally exited leader causes
`process_error`, even if that leader exited zero and wrote complete outputs.
Usage-limit classification takes precedence over this error as described below.
Independent parallel calls settle before group
failure is reported. Abrupt process death cannot promise that children have
stopped; that case follows the explicit recovery rule above.

On Windows the owned group is a job object. Each worker is created suspended,
assigned to its own job and resumed only once owned, so it cannot spawn before
ownership is established. If that setup fails, the suspended worker is
terminated and its exit confirmed before `launch_error` is recorded; when the
exit cannot be confirmed the launch stays unresolved. There is no cooperative
phase: handled timeouts and lingering descendants terminate the job
immediately. A descendant lingers when the job lists any member other than the
leader at the moment the leader is reaped. Settlement waits a bounded time for
the job to report no active processes; if it cannot, the launch stays
unresolved. Closing the controller's last job handle, including on a crash and
after an unconfirmed settlement, kills the job, but the runtime cannot observe
that, so the explicit recovery rule still applies. Assigning a worker whose
controller already runs inside a job requires Windows 8 or Windows Server 2012
or later.

An exception or keyboard interruption after reservation leaves the launch
unresolved even if cleanup ran. Explicit acknowledgment is still required;
cleanup without a committed completion record does not establish settlement.
An existing record directory without `run.json` is rejected, including after
an interrupted first open. Preserve it for inspection, confirm any old workers
have stopped, and deliberately choose a fresh run directory and allowances.

Retries of execution failures are bounded and explicit. Content corrections
are caller-owned calls carrying feedback and previous results. A bounded
workflow loop controls their allowance. These two budgets must not be
conflated.

Adapter factories explicitly declare their stdout protocol. The runtime selects
the terminal outcome before classifying its cause: intermediate retry errors
and ordinary task text do not establish failure. A recognized terminal quota,
billing or unrecovered rate-limit failure becomes nonretryable `usage_limit`,
including at exit zero. The harness handles short retries; after it gives up,
the workflow decides whether and when to try again. To continue the same history,
the caller explicitly approves the latest usage-stop launch ID and supplies
remaining allowance. The next reservation durably records that approval.
Repeating it after continuation or delivery is harmless, but cannot approve a
later usage stop. Ordinary retry rules govern subsequent non-usage failures.
Approval never bypasses unresolved-launch recovery.

A valid structured `usage_limit` problem remains a separate explicit stop signal.
Either kind of usage stop takes precedence over other completed-process failures,
including lingering children; a handled timeout remains `timeout`.
Other recognized terminal failures, malformed or missing completion evidence, and
nonzero exits become `process_error` unless a worker problem, invalid problem
file or cleanup failure already determines the result. A successful terminal
event still requires exit zero, clean process ownership and the declared files.

Generic commands declare no output protocol and use exit status and the file
protocol only. Stdout/stderr phrase scanning is not used. Protocol selection is
declared request material, not inferred from the worker's display name. Existing
committed outcomes are not reclassified. See [ADR 002](../adr/002-classify-terminal-harness-failures.md)
for the evidence, supported signals and accepted fallback limits.

## Limits

No exactly-once guarantee covers worker side effects. The caller must make
external effects repeatable or supply an appropriate recovery policy.
Cross-run cache reuse, process migration, distributed controllers, environment
pinning and general automatic recovery are outside the initial scope.

The public API and tested support claims are recorded in the package README
and harness evidence. This document states the intended contract; acceptance
tests and release evidence establish which parts the implementation meets.
