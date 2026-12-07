# Testing

## Rule

Every ticket adds or updates the tests for what it changes, in the same pull
request. A bug fix adds a regression case that fails before the fix. The
implementing agent writes the tests. The local suite must pass before anything
is pushed. Do not add dependencies without the ticket's selected solution.
Map each test and verification step to a listed In-scope scenario; see the
[review contract](review.md#review-contract).

## Test tickets

The Test issue type is for work whose whole outcome is test cases. A framework,
helpers, runner or CI job is a Feature. Tests belonging to another change stay
in that change's ticket. Test ticket commits use `Test[#N]:`.

## Roles

The implementation agent implements and fixes in the ticket's dedicated worktree. It does not
analyse code, reviews or CI. It runs the local checks and reports each result.
The orchestrator investigates, reads CI and supplies findings and failing
output to fix. With no review on XS and S, the local checks and CI verify
those tickets. A separate read-only
reviewer reviews the diff, changed tests and supplied CI results; it does
not run builds or checks. See the [campaign exceptions](process.md#autonomous-development-campaign-exceptions).

## Checks before commit

The implementation agent runs `uv sync` in a new worktree. It runs these
commands in the worktree before committing and reports each result.

```sh
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest
uv build
```

These commands exist and are mirrored by the `CI` workflow job.
Every PR runs the full required CI check; there is no PR-build skip
mechanism. This document records policy, not evidence of an executed check.

Commit and push only when all commands pass. The implementation agent reports
any failure with its output.

## CI result in the review

After opening or updating the PR, the orchestrator waits for CI:

```sh
gh pr checks <n> --repo Folt-CLI/fugue --watch
```

For each failed job, collect its failing output:

```sh
gh run view <run-id> --repo Folt-CLI/fugue --log-failed
```

Trim to the failing step, at most the last 200 lines. Re-run a job with no clear
cause once:

```sh
gh run rerun <run-id> --repo Folt-CLI/fugue --failed
```

A second failure is a finding. Include actual results and excerpts under
**CI result** in the review prompt because the read-only sandbox has no
network. A failed, cancelled or missing required job is a High finding;
include the excerpt or state plainly that no log exists. Post the review only
after CI finishes.

## Verification in the PR

List each local command and result, and each actual CI job and result after CI
finishes. State what did not run. Do not infer platforms or check results from
this policy.

## Standard paragraph for every implementation prompt

> Every ticket adds or updates the tests for what it changes, in the same pull
> request. A bug fix adds a regression case that fails before the fix. Write the
> tests and run `uv run pytest` (once the scaffold exists). Do not add dependencies
> without the ticket's selected solution. Do not analyse code, reviews or CI;
> implement and fix only. Run the commands in the plan and the project's
> agent instructions before committing and report each result. The orchestrator
> hands you review findings and failing CI output to fix.
