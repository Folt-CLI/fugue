# Fugue repository instructions

Read [the development process](docs/dev/process.md) before creating or updating
issues, analysing work, implementing changes or committing. Keep process docs
under docs/dev and GitHub issue forms under .github/ISSUE_TEMPLATE.

## Autonomous development campaign exceptions

For developing Fugue under `prompt.md` only:

- The orchestrator takes the developer's technical decision role: answers Questions,
  selects M/L solutions and decides review disputes from evidence. Record each
  as an **autonomous orchestrator decision**.
- The implementation agent implements and fixes; a separate reviewer session
  reviews read-only. The orchestrator does not write application code.
- The orchestrator may authorize and execute merges after the local checks and CI pass and the required
  review is clean. Record authorization against the exact head SHA; any new commit
  invalidates it. No blanket auto-merge is enabled.
- Real consent, missing credentials, billing and provider restrictions remain
  genuine blockers.

These exceptions apply only to this campaign. They do not change the Fugue
product: its default stays human solution selection and human merge approval.
Ordinary repository use retains developer selection and developer-only merging
unless the developer explicitly authorizes an agent for the specific PR head.

For ordinary developer decisions and merge rules below, apply the
[campaign exceptions](#autonomous-development-campaign-exceptions) when developing under `prompt.md`.

## Scope and decisions

- Read [GLOSSARY.md](GLOSSARY.md) before analysis or implementation. Use its
  terms in tickets, code names, analysis and commit messages. Add a new term in
  the same change that introduces it; never use a defined word in another sense.
- Record technical decisions in [the stack](docs/dev/stack.md) only after the
  developer selects them; do not infer one decision from another.
- Use `--repo Folt-CLI/fugue` on `gh` commands that accept it. Stack
  commands use the current checkout; API operations use explicit repository
  endpoints, and attachment downloads use their returned URLs.
- Use native parent and dependency relationships. Release work defaults to epic
  #1 unless a delivery group, Question or developer instruction specifies
  another parent.
- Cross-repository references use `owner/repo#N` or a full URL. Do not assume
  issue numbers identify issues in another repository.

## Issues and analysis

- Work items have exactly Summary, Scope, Analysis, Solution and Details. Fill
  Summary/Scope at creation; follow [Issue format](docs/dev/issue-format.md)
  for the remaining sections.
- See [working templates](docs/dev/working/README.md) for how a ticket is worked
  by its size and issue type.
- Implementation agents implement and fix only; they do not analyse code, reviews or CI. The orchestrator investigates. For XS, S, M and Questions the selection is recorded before implementation: by the developer when a trigger fired, otherwise by policy. XS and S carry their outcome and scenarios and are analysed in full, several together in an analysis batch. Follow [Testing](docs/dev/testing.md) for roles and handoffs.
- Ask the developer questions only on Question tickets and when a trigger parks a ticket, and give ticket tracking
  to background sub-agents; see
  [shared steps](docs/dev/working/README.md#shared-steps).
- Write Analysis inline in the ticket using the layout in
  [Issue format](docs/dev/issue-format.md#analysis-and-solution-selection).
  Attach findings as `<N>-code-findings.md` and the selected option's implementation
  scope `<N>-solution-<k>.md` using gh-attach; options have no files. Verify uploads and use real
  attachment links. Analyses and scopes use `GLOSSARY.md` terms exactly and no
  emojis.
- Reviews follow the [review contract](docs/dev/review.md#review-contract): only
  Blocking findings block a merge, judged against the scope's scenarios.
- Parents wait for closed children; see [closing rules](docs/dev/working/README.md#shared-steps).
- Set ticket and PR metadata; see [ticket planning](docs/dev/ticket-planning.md#at-issue-creation) and [PRs](docs/dev/workflow.md#pull-requests).
- Ticket work in its repository; see [repository rules](docs/dev/working/README.md#shared-steps).
- Use the release Epic format and closure; see [Epics](docs/dev/issue-format.md#epics).

## Commits and delivery

- Do not name the AI provider or model (for example Codex or Claude) in GitHub
  issues, comments, reviews, pull requests, PR descriptions or commit messages.
  Use roles: orchestrator, implementation agent, reviewer. Provider names belong
  only in configuration, code, tests and product documentation.

- The implementation agent runs `uv sync` in a new worktree. Before
  committing, it runs these checks and reports each result.

  ```sh
  uv run ruff format --check .
  uv run ruff check .
  uv run mypy
  uv run pytest
  uv build
  ```

- When implementation finishes, follow the size's review rule in
  [working templates](docs/dev/working/README.md). After the implementation
  agent reports the [checks before commit](docs/dev/testing.md#checks-before-commit),
  the orchestrator commits in the issue format, pushes and opens or updates the
  PR without another request. Only the developer merges; an agent merges
  only when instructed for that PR as the developer
  last saw it. If the Git branch changes afterwards, including conflict
  resolution or new Git commits, the instruction lapses: stop when checks are
  green and ask again. Never chain cleanup after a merge command that may have
  failed. Follow [Review](docs/dev/review.md) and
  [Stacked pull requests](docs/dev/stacked-prs.md).
- All agents, including delegated agents, must do implementation work
  in a dedicated Git worktree for the issue branch. Do not implement in the
  primary checkout or share one worktree between concurrent issue work. Fetch
  and fast-forward the base branch before creating the worktree.
- First commit: Initial[#1]: <short explanation>.
- Later commits: <Issue Type>[#<issue-number>]: <short explanation>, copying the
  exact issue type.
- Dependabot uses `Dependabot[#0]: <Dependabot's description>`, the only subject
  type that is not an issue type; `#0` needs no ticket, epic or issue. When dependency automation is configured, use that prefix; squash
  nonconforming PR commits into one with that subject. Always run a read-only review of
  every Dependabot PR using the diff, CI result and pasted dependency release
  notes to check workflows and code. Post exactly `No issues.` when clean;
  otherwise post findings as in [Review](docs/dev/review.md).
- Keep commits small and focused; group a multi-part ticket into several commits.
- Every commit body has **Summary** (why the commit exists) and, when it touches
  more than one thing or the reason is not obvious, **Changes**: bullets of
  "what changed: why it changed". See docs/dev/workflow.md.
- Start issue branches from `develop`, or from the lower branch of a stack, and
  target PRs to `develop`, or to the branch below in a stack. Promote
  releases from `develop` to `main` through a PR. Record requested changes on
  the ticket. Use the PR title and description format in
  docs/dev/workflow.md and record delivery and verification in the PR.
- Tests are part of every ticket; follow [Testing](docs/dev/testing.md).

## Repository conventions

- Use the issue type and fields described in
  [ticket planning](docs/dev/ticket-planning.md).
- Keep build outputs, local configuration and credentials
  out of Git.
- Use the PR template to record changes, owning issues, performed verification
  and material risks. Do not treat template placeholders as performed checks.
