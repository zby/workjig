# 009 — Group worker answers and problem reports under outputs

Status: accepted
Decision date: 2026-11-30
Recorded: 2026-11-30

## Context

A sandboxed worker needs to create either an answer or a problem report.
A directory grant can permit both creations while protecting the task inputs
and the controller's logs.

## Decision

Place the problem report at `outputs/.workjig/problem.json`. Keep captured
stdout and stderr at the launch root. A workflow can grant write access to
one existing directory for the duration of a launch.

## Considered alternatives

A launch-root problem file requires a second write grant. Placing it directly
under outputs would take `problem.json` away from tasks that deliver a file
with that name.

## Consequences

Declared output names are plain filenames, so the nested protocol path stays
separate from every caller-declared output. The worker can create extra files
under outputs. Workjig collects the declared names and checks the problem path.

## Reevaluate when

Revisit the layout if workers need several output directories with different
permissions.
