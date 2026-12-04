# Limitations and failure handling

The current Fugue release is **0.1.0**, available as an installable wheel; see
[wheel installation](getting-started.md#prerequisites). Its CLI coordinates local
Git worktrees, GitHub and the unmodified Claude and Codex CLIs; it requires those
tools and their credentials. It does not provision provider subscriptions,
GitHub Projects or repository process metadata. See
[getting started](getting-started.md) for prerequisites and
[configuration](configuration.md) for supported settings.

## Boundaries

- The configuration schema supports `claude` and `codex` providers and the
  analyst, implementer and reviewer roles. Provider capabilities and reported
  usage differ; a session can be resumed only where the provider supports it.
- Both bundled provider adapters require `subscription_login`, using your own
  sign-in to the unmodified provider CLI. The schema accepts `api_key` when
  explicitly set in TOML, but both adapters reject it when invoked. Provider
  fallback (`[[roles.<role>.fallback]]`) moves a whole call to the next listed
  provider when one is rate limited, not signed in or unreachable, but never to
  metered authentication and never carries a session between providers. Only
  structured signals count: Claude reports signed-out and outage through numeric
  API statuses; Codex has no signed-out signal, so only its rate limits and spawn
  failures switch. When every provider is unavailable the run ends
  provider-limited and `fugue resume` continues it.
- Workflow commands require a GitHub repository and Project configuration,
  ticket metadata and suitable permissions. A non-GitHub origin cannot be used
  to infer the repository; set `github.repo` explicitly when needed.
- The default gate assumes uv, Ruff, mypy and pytest. Other repositories need
  their own configured gate. Passing a local gate does not establish green CI.
- Default policy keeps solution selection and merge approval with the developer.
  A waiting state is not consent. Any new head commit invalidates approval.
  For a Question or Epic, `fugue run --authorise` lets the run approve and
  merge each child into the feature branch at its exact head SHA, for that
  invocation only; the feature pull request to `develop` always waits for your
  approval. The earlier review,
  decision, approval and merge commands are deprecated aliases until 0.4.0; the
  run covers them.
- In single-account GitHub use, reviews use COMMENT because the author cannot
  approve their own pull request. A clean required review and Fugue approval
  still have distinct purposes. See [reviewer identity setup](reviewer-identity.md)
  for the separate identity setting.
- A Question or Epic is delivered through one feature branch and one feature
  pull request; Fugue does not use `gh stack`. The feature branch starts at the
  head of `develop` when it is created and is never updated from `develop`
  afterwards: if `develop` moves on and the feature pull request then conflicts
  or fails CI, the run stops at `blocked` and you resolve it on the feature
  branch. A CI failure on the feature pull request is not repaired by the
  implementer, because it has no scope of its own. Children stay open until
  the feature pull request merges; run a child only through its parent, since
  `fugue run N` of a child on its own does not target the feature branch.
- A single ticket with an open blocker stops at `blocked` with
  `Open blockers must merge first`. Merge the blocker first, or run the parent
  of both.
- Posting reviews as a reviewer app requires registration, installation for the
  repository, a saved local private key, OpenSSL and
  `github.reviewer_identity_separate = true`; see
  [reviewer identity setup](reviewer-identity.md). Replies and thread resolution
  retain their existing credentials.
- `fugue setup protection` reads the recommended branch protection rules: at least one
  approving review, dismissal of stale reviews and conversation resolution. It
  does not apply or change protection. Required approving reviews need the
  configured reviewer app or another reviewer identity; single-account COMMENT
  reviews do not satisfy them. See [branch protection](reviewer-identity.md#branch-protection)
  for setup, read permissions and the single-account fallback.
- Follow-up hardening work remains deferred and is collected in
  [issue #53](https://github.com/Folt-CLI/fugue/issues/53).
- The run store and artifacts are local. Keep their directory to inspect or
  resume a run. Output is bounded by `max_output_bytes`; usage and cost data
  are limited to what providers report, and cost estimates are not a bill.

## Parallel runs

- Runs of one ticket are exclusive: a second `fugue run` of the same ticket in
  the same repository exits with code 3 and names the process holding the
  ticket lock. After a killed process the next run recovers the lock and
  resumes the unfinished run. If the lock file is held but its recorded process
  is not running, stop any remaining processes holding the file; never delete it.
- `fugue run` accepts several ticket numbers, runs at most
  `limits.max_concurrent_runs` at once, labels progress lines `[#N]` and prints
  a summary. A ticket with an open blocker is skipped. Skipped and
  lock-conflicted tickets exit with code 3. A run of a Question or Epic works
  its children on one feature branch, at most `limits.parallel_children` at
  once; a Question child without an answer stops only the children that depend
  on it, and the run exits with code 7 until you answer it with
  `fugue question` and run again.
- Shared Git steps in the primary checkout are serialised across processes by a
  repository lock; agent work is not.
- Concurrent runs in one process share the provider cool-down, so one run's
  limit makes the next call in another run start with the next provider. The
  cool-down is not shared across processes or kept across restarts, and there is
  no throttle or backoff. A run whose providers are all unavailable ends
  provider-limited (exit code 5) while others go on.
- `resume`, `review start`, `review decide`, `approval record` and `merge` do not
  take the ticket lock.

## Question run limitations

- A crash, killed process or closed screen skips the end check. Talk since the last idea save cannot be recovered into the next conversation, and unfinished experiments are lost. Confirmed writes, answers already recorded in Details and reports already attached stay on the tickets. If the run was interrupted, a Status it already moved may also remain. Run `fugue work N` again to pick up from the saved material and clear abandoned experiment folders. Only a folder that Fugue marked as its own is cleared: if another folder has the expected name, the run stops and names it so you can move or remove it.
- The ticket lock for `fugue work` covers local processes sharing the same user state directory, including runs from other checkouts of the same repository. It works on one machine and cannot prevent someone on another machine from working the same Question.
- Experiments require Linux with Bubblewrap at `/usr/bin/bwrap`, a successful isolation check and a provider that supports the per-experiment spend threshold. If Fugue cannot enforce isolation, the turn limit or the spend checks, the experiment does not run and Talk reports the reason.
- Experiments cannot read committed environment files, private keys or credential files that Fugue recognises by their conventional names. Fugue copies example environment files only if they contain no values. A secret written inside ordinary code, a comment or an unconventionally named file is not detected.

See [Work a Question](workflow.md#work-a-question) for the confirmation and recovery flow.

## Exit codes

The CLI maps run outcomes to these codes:

| Code | Meaning |
| --- | --- |
| `0` | Command completed normally, including workflow states waiting for CI, a decision or merge approval |
| `2` | Usage, configuration or input error, including an unknown run id |
| `3` | Run blocked; inspect reported problems and supply the missing prerequisite or decision |
| `4` | Run failed or an execution error occurred |
| `5` | Run provider-limited |
| `6` | Run interrupted |

For several tickets the highest-precedence code applies: interrupted (6), then
failed or error (4), provider-limited (5), then blocked, skipped or
lock-conflicted (3), otherwise 0.

For `setup protection`, 0 means every checked rule is satisfied, 3 means a missing rule
or an explicitly unprotected branch, and 4 means protection could not be read or
another execution error occurred. Read errors take precedence over missing
rules. A permission refusal or ambiguous 404 is a read error, not evidence of an
unprotected branch.

An exit code of zero alone does not mean the ticket was merged or even that the
run completed. Check the printed state and `report runs`. CLI argument parsing can
also return code 2 before a run is created.

## Recovery

For an existing example run id of 1:

```sh
uv run fugue report runs 1
uv run fugue resume 1
```

Inspect status and the reported problem first, then correct it before resuming.
Use the same repository, configuration and state directory. Resume can reconcile
operations recorded before interruption; deleting local state removes the
information needed for that recovery. It does not create missing human decisions.

For configuration errors, inspect the file with `setup config`; correct unknown
keys, malformed TOML, non-positive limits or missing GitHub Project settings.
For provider-limited outcomes, address the provider's sign-in or quota condition
before retrying. For interruption, preserve the worktree and local state.
For a failed gate or CI, inspect the failing output and fix the cause; raising
the repair limit does not repair the failure. When approval is stale, review the
new head and request fresh approval through the [workflow](workflow.md).

These examples describe real workflow commands. Starting, reviewing, resuming,
applying children, approving or merging can make external calls or changes;
help and configuration inspection do not establish that those services are ready.
