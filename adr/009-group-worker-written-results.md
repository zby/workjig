# 009 — Group worker-written files under one writable directory

Status: accepted
Decision date: 2026-11-30
Recorded: 2026-11-30

## Context

A sandboxed worker needs to create its declared outputs, an optional problem
report, and an optional evidence file. A single directory write grant should
permit all of those creations while keeping task inputs, the prompt, captured
logs, and native-session receipts outside the grant.

## Decision

Place all worker-written files under `writable/` inside each launch directory:

- `writable/outputs/` holds caller-declared outputs (`{output_dir}`), starting
  empty.
- `writable/problem.json` holds structured worker problem reports
  (`{problem_file}`).
- `writable/<evidence_file>` (default `writable/evidence.json`) holds optional
  worker evidence (`{evidence_file}`).

Expose the shared grant root as `{writable_dir}` and `LaunchFiles.writable`.
Keep `prompt.txt`, `inputs/`, `stdout.log`, `stderr.log`, and
`native-session.json` at the launch root, outside `writable/`. Reject
`evidence_file` names that collide with `outputs` or `problem.json`
case-insensitively (ignoring trailing dots).

## Considered alternatives

- Keeping `problem.json` and `evidence.json` at the launch root requires either
  multiple write grants or opening the launch root itself, exposing controller
  files and logs.
- Placing `problem.json` directly under `outputs/` would reserve that filename
  and block tasks that deliver an output named `problem.json`.
- Nesting a hidden directory such as `outputs/.workjig/problem.json` pollutes
  `outputs/`, can trip dotfile guards or glob rules in harnesses, and still
  leaves `evidence.json` outside the grant.
- Using separate sibling directories (`outputs/` and `status/`) keeps
  `outputs/` clean but requires two directory write grants.

## Consequences

`outputs/` stays empty before launch and contains only caller-declared outputs,
so a task can deliver `outputs/problem.json` or `outputs/evidence.json` without
collision. A workflow can grant write access to one existing directory
(`writable/`) for all worker-written files. Because the worker can modify
entries inside `writable/`, Workjig checks that neither `writable/` nor
`writable/outputs/` has been replaced with a symlink or non-directory before
trusting their contents.

## Reevaluate when

Revisit the layout if workers need separate writable directories with different
permissions.
