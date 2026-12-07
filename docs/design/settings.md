# Settings

## Layers

**Built.** Settings come from files in layers. Each layer overrides the one before it. The developer suggested the structure ("a .fugue/ directory is better with a config.toml file, and we can do fugue config local/global") and approved it with two tweaks, which are built.

From the weakest to the strongest:

1. The default in the code.
2. **Global**: `~/.config/fugue/config.toml` (or `$XDG_CONFIG_HOME/fugue/config.toml`), for every repository on the machine.
3. **Local**: `.fugue/config.toml` in the repository. It is meant to be committed and shared.
4. **Private**: `.fugue/config.local.toml` in the repository, the developer's alone, git-ignored.
5. **Environment variables.**
6. **Command-line flags.**

The repository is found by walking up from the current directory to the first folder with a `.git`. A settings file is read only when it exists.

`.fugue/runs/` (the run records) and `.fugue/config.local.toml` are git-ignored, and `.fugue/config.toml` is not, so a shared setting such as the project number can be committed.

The old `fugue.toml` is no longer read. The developer: "REMOVE THIS NO NEED TO BE BACKWARDS COMPATIBLE".

## Rules

- **Local-only settings** belong to one repository and are never taken from the global file, and `fugue config set --global` refuses them. The developer: "certain things CANT be set to the global one, i do not want a global setting for github.project since its local only." Today these are `github.project` and `work.base_branch`.
- **Secrets are never read from a file**, and cannot be written to one. The GitHub token is an environment variable only.
- A value is checked against the setting's type when it is written. A table, such as the gate, is given as JSON.
- Writing keeps the rest of the file, comments included.
- An empty environment variable counts as unset.

## `fugue config`

- `fugue config list`: every setting, its value, and which file or variable it comes from, then the settings files and whether each exists. A local-only setting found in the global file is flagged as having no effect.
- `fugue config get KEY`: the value alone, for scripts. Exit code 1 when it is not set.
- `fugue config set KEY VALUE`: written to `.fugue/config.toml` by default, `--private` for the private file, `--global` for the global file. A `--private` write warns when git is not ignoring the file.
- `fugue config unset KEY`: removes it from a file so the next layer down applies.

## Every setting

| Setting | Environment variable | Default | Notes |
| --- | --- | --- | --- |
| `github.token` | `GITHUB_TOKEN` | required | Environment only. Needs the `project` scope for project fields. |
| `github.api_url` | `GITHUB_API_URL` | `https://api.github.com` | Another API address, such as the local stub. |
| `github.project` | `GITHUB_PROJECT` | none | The project number for ticket fields and status. Local-only. Also `fugue work --project`. |
| `work.todo_status` | `FUGUE_WORK_TODO_STATUS` | `S0: To Do` | The only status a ticket may have when work starts on it. A unit at `work.started_status` or `work.review_status` can be continued. |
| `work.analysis_status` | `FUGUE_WORK_ANALYSIS_STATUS` | `S1: In Analysis` | The status while the plan is made. |
| `work.ready_status` | `FUGUE_WORK_READY_STATUS` | `S2: Ready for Implementation` | The status once the plan is written. |
| `work.started_status` | `FUGUE_WORK_STARTED_STATUS` | `S3: In Implementation` | The status while the unit is implemented. |
| `work.review_status` | `FUGUE_WORK_REVIEW_STATUS` | `S4: In Review` | The status while the unit is reviewed. |
| `work.done_status` | `FUGUE_WORK_DONE_STATUS` | `S5: Done` | The status once the checks have passed. |
| `work.disposition_field` | `FUGUE_WORK_DISPOSITION_FIELD` | `Disposition` | The field set when an M is merged. |
| `work.unit_disposition` | `FUGUE_WORK_UNIT_DISPOSITION` | `Developed` | Its value for the units of the M. |
| `work.parent_disposition` | `FUGUE_WORK_PARENT_DISPOSITION` | `Merged` | Its value for the M. |
| `work.ci_timeout` | `FUGUE_WORK_CI_TIMEOUT` | `1800` | The longest to wait for the pull request's checks, in seconds. |
| `work.ci_interval` | `FUGUE_WORK_CI_INTERVAL` | `15` | How often to look at them, in seconds. |
| `work.ci_grace` | `FUGUE_WORK_CI_GRACE` | `60` | How long to wait for the first check before taking the repository to have none. |
| `work.status_field` | `FUGUE_WORK_STATUS_FIELD` | `Status` | The project field that holds the status. |
| `work.worktree_root` | `FUGUE_WORK_WORKTREE_ROOT` | `.worktrees` in the main checkout | One folder per branch under it. A relative value is relative to the main checkout. |
| `work.base_branch` | `FUGUE_WORK_BASE_BRANCH` | the repository's default | Local-only. |
| `work.slug_length` | `FUGUE_WORK_SLUG_LENGTH` | 40 | The longest slug in a branch name. |
| `work.gate` | `FUGUE_WORK_GATE` | none | A table of check name to command, run in order. |
| `work.gate_timeout` | `FUGUE_WORK_GATE_TIMEOUT` | 1800 | Seconds one check may run. |
| `work.auto` | `FUGUE_WORK_AUTO` | false | Answer the permission questions. Also `--auto`. |
| `work.headless` | `FUGUE_WORK_HEADLESS` | false | Print progress as lines. Also `--headless` and `FUGUE_HEADLESS`. |
| `work.quiet` | `FUGUE_WORK_QUIET` | false | Show only the final line. Also `--quiet`. |
| `work.record_runs` | `FUGUE_WORK_RECORD_RUNS` | true | Write the run's events to `.fugue/runs/`. |
| `work.runs_dir` | `FUGUE_WORK_RUNS_DIR` | `.fugue/runs` | Where the records go. |
| `agents.interview` | `FUGUE_AGENTS_INTERVIEW` | none | Retained interview guidance setting. The Question flow has its own prompt. |
| `agents.logic` | `FUGUE_AGENTS_LOGIC` | none | The same for the analysis agent. |
| `agents.delegator` | `FUGUE_AGENTS_DELEGATOR` | none | The same for the Delegator. |
| `agents.plan` | `FUGUE_AGENTS_PLAN` | none | The same for the plan agent. |
| `agents.implementation` | `FUGUE_AGENTS_IMPLEMENTATION` | none | The same for the implementation agent. |
| `agents.reviewer` | `FUGUE_AGENTS_REVIEWER` | none | The same for the reviewer. |
| `agents.conversation` | `FUGUE_AGENTS_CONVERSATION` | none | The same for the conversation agent. |
| `agents.delegator_provider` | `FUGUE_AGENTS_DELEGATOR_PROVIDER` | `claude` | The agent kit of the Delegator: `claude` or `codex`. The analysis agent has no such setting, because only one kit gives it its question tools. |
| `agents.plan_provider` | `FUGUE_AGENTS_PLAN_PROVIDER` | `claude` | The same for the plan agent. |
| `agents.implementation_provider` | `FUGUE_AGENTS_IMPLEMENTATION_PROVIDER` | `codex` | The same for the implementation agent. With either kit its commands are not sandboxed: they run with the developer's access and network, with the GitHub tokens left out of their environment. With `claude` a plain `git push` or `gh` is also refused. Neither stops it from pushing or merging with credentials it finds on the machine. |
| `agents.reviewer_provider` | `FUGUE_AGENTS_REVIEWER_PROVIDER` | `codex` | The same for the reviewer. |
| `experiment.max_turns` | `FUGUE_EXPERIMENT_MAX_TURNS` | 30 | Maximum turns for one Question experiment. |
| `experiment.max_budget_usd` | `FUGUE_EXPERIMENT_MAX_BUDGET_USD` | 2 | Per-experiment USD threshold for stopping further model calls. The last call can cross the threshold. |
| `experiment.model` | `FUGUE_EXPERIMENT_MODEL` | `haiku` | Model for Question experiments. |

## Not decided

- **Open.** Which model serves each role, and the model tier for each ticket size. There is no setting for it yet; the agent kit of a work role has one. The developer said to stay on mid tiers for now.
- **Open.** The limits for gate repairs and review rounds.
- **Open.** The Backlog milestone's name and the Priority value used for follow-ups are fixed in the design but are not settings.

## Where the project is set, in practice

`GITHUB_PROJECT` was awkward to export for each workflow. The answer is the file layer: `fugue config set github.project 2` in the repository writes `.fugue/config.toml`, so nothing has to be exported. In this repository it is set to 2, the Folt-CLI project.

In this repository the local file sets `github.project` to 2 and a gate of four checks (the formatter, the linter, the type checker on `src`, and the build). The tests are left out of that gate because the old tests do not run against the new code. The file is not committed yet.
