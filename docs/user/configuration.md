# Configuration

Fugue reads TOML validated by
[`src/fugue/config/schema.py`](../../src/fugue/config/schema.py). Unknown keys
are rejected. A missing configuration file uses defaults; an explicitly requested
file that cannot be read, malformed TOML or invalid values produces an error.

## Discovery and inspection

Commands accept `--config` and `--repo-root` after the command name. Without
`--repo-root`, the repository root is the Git top level of the current directory.
Fugue reads `fugue.toml` there if present. `--config` chooses a file instead;
there is no layered merge of multiple files. Omitted fields retain their defaults.

```sh
uv run fugue setup config
uv run fugue setup config --config /path/to/fugue.toml --repo-root /path/to/repository
```

`setup config` prints the effective configuration as TOML, omitting unset optional
values. It can inspect defaults outside a Git repository. It does not verify
provider sign-in, GitHub access or Project setup.

## Example

This example sets the GitHub Project and makes the default roles and authentication
mode explicit. Replace the GitHub values before use.

```toml
[github]
repo = "OWNER/REPOSITORY"
project_owner = "OWNER"
project_number = 2

[roles.analyst]
provider = "claude"
authentication_mode = "subscription_login"

[roles.implementer]
provider = "codex"
authentication_mode = "subscription_login"

[roles.reviewer]
provider = "codex"
authentication_mode = "subscription_login"
```

## Roles and authentication

Each role (`analyst`, `implementer`, `reviewer`) accepts:

| Field | Values and default |
| --- | --- |
| `provider` | `claude` or `codex`; defaults as in the example |
| `model` | Optional string; unset by default |
| `authentication_mode` | `subscription_login` by default; the schema also accepts `api_key`, but both bundled adapters reject it when invoked |

Omitted roles keep their defaults. If you supply a role table, include its
`provider`. Both bundled provider adapters currently require `subscription_login`,
using your own sign-in to the unmodified provider CLI. The schema accepts `api_key`
when explicitly set in TOML, but both adapters reject it when invoked. Credentials
belong in the provider's supported environment or sign-in mechanism, not in this
file. There is no automatic fallback to metered authentication.

### Provider fallback

A role may list further providers, tried in order when the role's own provider is
unavailable (rate or usage limited, not signed in, or unreachable):

```toml
[roles.implementer]
provider = "codex"

[[roles.implementer.fallback]]
provider = "claude"
model = "example-model"
```

Each `[[roles.<role>.fallback]]` entry accepts `provider` (`claude` or `codex`),
an optional `model` and `authentication_mode`. A provider must not repeat within
one role, and an entry never accepts `api_key`: fallback never uses metered
authentication. The whole call moves to the next provider; a provider is skipped
without a call when it lacks a capability the call needs.

After a provider is unavailable it is skipped for `limits.provider_cooldown_seconds`
(default 300, must be positive) while a later provider in the chain can serve the
call. When every provider is in cool-down they are tried in order anyway. The
cool-down is kept in memory for the current process only.

`fugue report overview` reads at most `limits.overview_max_tickets` open tickets
(default 100, must be positive) and reuses a cached analyst summary for
`limits.overview_cache_seconds` (default 300, must be positive) while the
gathered facts are unchanged.

## GitHub

| Field under `[github]` | Default and meaning |
| --- | --- |
| `repo` | Unset; infer `OWNER/REPOSITORY` from the GitHub `origin` remote |
| `project_owner` | Unset; required for workflow commands |
| `project_number` | Unset; positive integer, required for workflow commands |
| `reviewer_identity_separate` | `false`; single-account reviews use COMMENT because GitHub forbids author self-approval |
| `resolve_token_env` | Unset; optional name of the environment variable holding a token for resolving review threads; otherwise use the normal environment |

Use `fugue setup reviewer-app` to register a private reviewer app; see
[reviewer identity setup](reviewer-identity.md) for permissions, key storage and
`reviewer_identity_separate`. Fugue does not yet post reviews as the reviewer app.

`resolve_token_env` is a variable name, not the token itself. Its value must be
non-empty after whitespace is stripped.

## Paths and local state

These optional top-level keys must appear before any TOML table header:

| Field | Default and meaning |
| --- | --- |
| `worktrees_root` | A sibling directory of the repository, named `<repository-name>-worktrees` |
| `state_dir` | `$XDG_STATE_HOME/fugue`, or `~/.local/state/fugue` when `XDG_STATE_HOME` is unset |

Use absolute paths for predictable behavior across working directories. The state
directory contains `fugue.db` and `artifacts/`. It retains run progress,
operations, approvals, usage records and artifacts. Keep it available when
resuming. Artifacts have SHA-256 checksums. Local state and artifacts can include
repository content and provider output; protect them as you would the checkout.

## Limits

All integer fields under `[limits]` must be greater than zero.

| Field | Default | Meaning |
| --- | --- | --- |
| `max_repair_attempts` | `3` | Repair limit for one stage |
| `max_concurrent_runs` | `1` | Maximum concurrent runs |
| `parallel_children` | `1` | Most children of a Question or Epic worked at once on its feature branch; `1` works them one at a time, blockers first, then by Priority and ticket number |
| `analysis_batch_size` | `5` | Most ready S and XS children analysed together in one analysis batch, one analyst call; M and L are always analysed one agent per ticket |
| `database_wait_seconds` | `30` | Seconds to wait for the run database when another Fugue process is writing |
| `agent_timeout_seconds` | `3600` | Agent call timeout |
| `max_output_bytes` | `65536` | Output capture limit |
| `ci_poll_interval_seconds` | `20` | CI polling interval |
| `ci_timeout_seconds` | `3600` | CI waiting timeout |
| `overview_max_tickets` | `100` | Most open tickets `fugue report overview` reads |
| `overview_cache_seconds` | `300` | Seconds a cached `fugue report overview` summary stays valid |
| `infrastructure_markers` | See below | Strings used to recognize infrastructure failures |

Default infrastructure markers are `runner lost`,
`the runner has received a shutdown signal`, `econnreset`,
`temporary failure in name resolution`, `503 service unavailable` and
`no space left on device`. A supplied list replaces the default list. Entries
are stripped and case-folded; blank entries are invalid.

## Experiment settings

`fugue work` reads the `[experiment]` table for each experiment proposal. Inspect the effective values and their sources with `fugue config list`. Set a value with `fugue config set experiment.max_turns 20`, or put the table in the applicable settings file. From lowest to highest precedence, the files are `$XDG_CONFIG_HOME/fugue/config.toml` (default `~/.config/fugue/config.toml`), the repository’s `.fugue/config.toml` and its `.fugue/config.local.toml`. Environment variables override the files.

| Field under `[experiment]` | Environment variable | Default | Meaning |
| --- | --- | --- | --- |
| `max_turns` | `FUGUE_EXPERIMENT_MAX_TURNS` | `30` | Positive integer maximum number of agent turns per experiment |
| `max_budget_usd` | `FUGUE_EXPERIMENT_MAX_BUDGET_USD` | `2.0` | Positive, finite spend threshold in US dollars per experiment |
| `model` | `FUGUE_EXPERIMENT_MODEL` | `"haiku"` | Lower-cost default for the experiment agent, set independently of the conversation agent |

Fugue checks spend after each model call and stops the experiment once it reaches the threshold. The last call can cross the threshold. Fugue runs experiments only when it can isolate the sandbox and enforce the turn limit and spend checks. See [how experiments run](workflow.md#run-an-experiment).

## Repository policy

| Field under `[policy]` | Default and meaning |
| --- | --- |
| `commit_subject_max` | `72`; positive maximum subject length |
| `autonomy_profile` | `human`; also accepts `campaign` |
| `gate_commands` | The argument arrays below |
| `size_rules` | The per-Size defaults below |

Default gate configuration:

```toml
[policy]
gate_commands = [
  ["uv", "run", "ruff", "format", "--check", "."],
  ["uv", "run", "ruff", "check", "."],
  ["uv", "run", "mypy"],
  ["uv", "run", "pytest"],
  ["uv", "build"],
]
```

Each command is an argument array, not a shell command string. Replace the list
with the target repository's gate; required tools must already be installed.

| Size | `analysis` | `review` | `max_components` | `selection` |
| --- | --- | --- | --- | --- |
| XS | `"full"` | `false` | `1` | `"policy"` |
| S | `"full"` | `false` | `1` | `"policy"` |
| M | `"full"` | `true` | `2` | `"policy"` |
| L | `"full"` | `false` | Unset (no maximum) | `"developer"` |
| XL | `"none"` | `false` | `0` | `"developer"` |

`analysis` is `"none"`, `"scope"` or `"full"`. `"full"` publishes the
options, a recommendation, the findings, the scope of the recommended option and a check of the four triggers. XS and S are analysed in full by default: there is no review behind them, so the analysis is complete, never abbreviated. `"scope"` is not a default but stays available: it scopes the ticket when its
run starts, asking the analyst for the allowed files, scenarios and verification,
and re-sizes the ticket to M when it does not fit the code. A ticket that already carries a scope attachment, such as an XS or S made by `fugue new`, is not analysed again. With `selection = "policy"`
the recommendation is selected without you when no trigger fired, and the run goes on to
implement; a fired trigger waits for you as before. `selection = "developer"` always
waits.

In a parent run, the ready S and XS children with no selected solution are analysed together in analysis batches of at most `limits.analysis_batch_size`, taken by Priority, then ticket number; each still gets its own complete analysis, trigger check and selection. A child is analysed only when it is ready, with no open blocker, and every M child and M Question waits the same way. A lone `fugue run N` on one S or XS ticket is a batch of one. See [the workflow](workflow.md#analysis-batches).

Override a Size with a table such as `[policy.size_rules.S]`, supplying `analysis`
and `review` and, optionally, `max_components` and `selection`. Omitted Sizes retain
their defaults. TOML has no null literal; omit an optional field to leave it unset.

The default `human` profile preserves developer solution selection and explicit
approval. `campaign` represents the repository's
[autonomy exceptions](../dev/process.md#autonomous-development-campaign-exceptions);
choosing the value is not a substitute for actual consent or credentials. The
`human` profile still stops each child of a Question or Epic at its merge
approval unless you pass `fugue run --authorise` for that invocation, and always
stops at the approval of the feature pull request.

### Interview configuration

The interview uses the analyst role (default provider `claude`). The stand-in
role is used only with `fugue question --automatic` and is omitted from the
`fugue run` role table and its authentication warnings.

| Role | Default provider | Default tier for Size L |
| --- | --- | --- |
| `stand_in` | `codex` | `medium` |

Configure it with `[roles.stand_in]` (`provider`, `model`, `tier`,
`authentication_mode`, `fallback`) and `[policy.tier_rules.stand_in]` (`L`).

| Limit under `[limits]` | Default | Meaning |
| --- | --- | --- |
| `interview_max_turns` | 10 | Positive maximum of person or stand-in messages plus analyst replies; the initial analyst reply is additional. |
| `interview_call_timeout_seconds` | 300 | Positive timeout for each analyst or stand-in call. |
| `interview_automatic_max_seconds` | 1800 | Positive wall clock bound for the whole automatic interview; expiry requires human continuation. |

Every interview call records usage under `analyst` or `stand_in`; inspect it with
`fugue report usage --by role`. A stand-in never selects an Analysis option.
