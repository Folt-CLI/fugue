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
- Each project specifies its checks in its agent instructions. Fugue also waits
  for the pull request's checks.
- Default policy keeps solution selection and merge approval with the developer.
  A waiting state is not consent. Any new head commit invalidates approval.
  The earlier review, decision and approval commands are deprecated
  aliases until 0.4.0; the run covers them.
- In single-account GitHub use, reviews use COMMENT because the author cannot
  approve their own pull request. A clean required review and Fugue approval
  still have distinct purposes. See [reviewer identity setup](reviewer-identity.md)
  for the separate identity setting.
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

- `fugue run N` takes the branch lock of M #N for the whole run. While a live
  run holds it, a second `fugue run` of the M, or `fugue work` on one of its
  units, is refused. A lock left by a run that is no longer running is taken
  over only when you answer Yes. See
  [Run an M in batches](workflow.md#run-an-m-in-batches).
- Shared Git steps in the primary checkout are serialised across processes by a
  repository lock; agent work is not.
- Concurrent runs in one process share the provider cool-down, so one run's
  limit makes the next call in another run start with the next provider. The
  cool-down is not shared across processes or kept across restarts, and there is
  no throttle or backoff. A run whose providers are all unavailable ends
  provider-limited (exit code 5) while others go on.
- `resume`, `review start`, `review decide` and `approval record` do not
  take the ticket lock.

## Question run limitations

- A crash, killed process or closed screen skips the end check. Talk since the last idea save cannot be recovered into the next conversation, and unfinished experiments are lost. Confirmed writes, answers already recorded in Details and reports already attached stay on the tickets. If the run was interrupted, a Status it already moved may also remain. Run `fugue work N` again to pick up from the saved material and clear abandoned experiment folders. Only a folder that Fugue marked as its own is cleared: if another folder has the expected name, the run stops and names it so you can move or remove it.
- The ticket lock for `fugue work` covers local processes sharing the same user state directory, including runs from other checkouts of the same repository. It works on one machine and cannot prevent someone on another machine from working the same Question.
- Experiments require Linux with Bubblewrap at `/usr/bin/bwrap`, a successful isolation check and a provider that supports the per-experiment spend threshold. If Fugue cannot enforce isolation, the turn limit or the spend checks, the experiment does not run and Talk reports the reason.
- Experiments cannot read committed environment files, private keys or credential files that Fugue recognises by their conventional names. Fugue copies example environment files only if they contain no values. A secret written inside ordinary code, a comment or an unconventionally named file is not detected.

See [Work a Question](workflow.md#work-a-question) for the confirmation and recovery flow.

## Decision limitations

- A tool that fakes a terminal passes the check for a real terminal and can answer a decision. Fugue does not defend against it.
- A decision that the ticket already answers is asked again. The agents are told to read the Decisions table first, and Fugue does not detect repeats.
- The plan agent cannot raise a decision. It can only ask for promotion, so a missing decision found while planning is not covered.

See [When an agent needs a decision](workflow.md#when-an-agent-needs-a-decision).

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
For a failed custom command or pull request check, inspect the failing output
and fix the cause. When approval is stale, review the
new head and request fresh approval through the [workflow](workflow.md).

These examples describe real workflow commands. Starting, reviewing, resuming,
applying children, approving or merging can make external calls or changes;
help and configuration inspection do not establish that those services are ready.
