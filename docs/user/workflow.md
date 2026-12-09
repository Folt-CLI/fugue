# Workflow

A run executes the workflow for one ticket and retains progress in the local run
store. A role is an agent job: analyst, implementer or reviewer. A stage is a
named step such as analyse, implement, verify or review. See the
[glossary](../../GLOSSARY.md) for the precise terms.

Examples below assume you are in the target repository and Fugue is available
through `uv run`. When using a separate Fugue source checkout, append
`--repo-root /path/to/repository` to each command. Use `--config` consistently
when the configuration is outside the repository's `fugue.toml`.
Ticket 47 and run 1 are examples; replace them with actual ids.

## Command names in 0.3.0

Reporting and setup commands use grouped names in 0.3.0. Use the new
invocations below; arguments and options follow the new command name. The old
invocations remain as deprecated aliases until 0.4.0, as do the earlier review,
decision and approval commands, which `run` now covers.
See [Deliver with `fugue merge`](#deliver-with-fugue-merge) for delivery.

| Old invocation | New invocation |
| --- | --- |
| `fugue status` | `fugue report runs` |
| `fugue usage` | `fugue report usage` |
| `fugue timing` | `fugue report timing` |
| `fugue overview` | `fugue report overview` |
| `fugue config show` | `fugue setup config` |
| `fugue protection` | `fugue setup protection` |
| `fugue reviewer-app setup` | `fugue setup reviewer-app` |

## Start and inspect

```sh
uv run fugue run 47
uv run fugue run 47 --to-green
uv run fugue report runs
uv run fugue report runs --ticket 47
uv run fugue report runs 1
```

`run` drives a ticket to a pull request; `--to-green` also waits for green CI.
On a Question or Epic it works the children on one feature branch; see
[Run a Question or Epic on a feature branch](#run-a-question-or-epic-on-a-feature-branch).
These are alternative starting commands. They can invoke providers and mutate
Git, the filesystem and GitHub. The workflow validates the ticket, uses a
worktree, implements the selected scope, verifies changes and delivers a pull
request. A ticket whose Size analyses in full (XS, S, M and L by default) is analysed first; it stops for solution selection when a trigger fired or its Size rule leaves the selection to you.
A Size XL Epic groups release work and is not an implementation ticket.

`report runs` lists up to 20 recent runs, optionally filtered by ticket. A run detail
shows stage attempts, operations, approvals and usage records. Follow the printed
state, problems and next action; a successful command can still be waiting for
a human decision.

## Overview

```sh
uv run fugue report overview
uv run fugue report overview --no-summary
uv run fugue report overview --refresh
```

`report overview` prints the repository overview: one report of the current
repository's open tickets, pull requests and unfinished runs. It changes
nothing: no ticket, Status, comment, pull request or run is created or modified,
and a missing run store is not created. It needs `github.project_owner` and
`github.project_number`; outside a Git repository, without an `origin` remote or
without those settings it prints an `error:` line and exits with 2 before any
GitHub or agent call.

The report holds, in order: a header, `note:` lines, an optional summary, open
tickets grouped by Status (ticket, type, size, priority, title), Epic and
Question progress as `closed/total` children, tickets ready to start with
`fugue run N`, blocked tickets with `blocked by #A, #B` (closed blockers are not
counted), items waiting for a decision with their command, open pull requests,
unfinished runs, the five most recently merged pull requests and the five most
recently closed tickets. An empty section prints `<title>: none`.

- A ticket is ready to start when it passes the readiness checks of `run`, has
  Status S0 or S3 (XS/S) or S3 (M/L), is not a Question, Epic or XL and has no open
  blocker.
- A ticket is waiting for a decision when it is an M/L ticket, a Question or an XS/S ticket parked at S1 with
  an Analysis and no `[Selected Solution]` marker (`fugue question N`), or when
  a local run is in `waiting_for_selection`, `waiting_for_decision` or
  `waiting_for_merge_approval`, shown with the exact command that continues it.
- A pull request shows its CI check counts as `pass/fail/pending`, its GitHub
  review decision and `approved yes` only when a valid merge approval for that
  pull request matches its current head SHA (shown as the first 7 characters).
  After a new head the same pull request shows `approved no`.
- Unfinished runs are the runs of this repository that are not completed,
  newest first, at most 20, with the time since their last activity and the
  `next:` command.

At most `limits.overview_max_tickets` open tickets are read; if more exist the
report says `note: showing N of more than N open tickets`. A ticket that cannot
be read (for example absent from the project) is listed as `note: could not
read #N: reason` and the rest still prints. When GitHub cannot be reached the
report prints `note: GitHub unreachable (...); showing local runs only`, still
lists the unfinished runs, skips the summary and exits with 0.

Unless `--no-summary` is given, the analyst role writes a short summary of the
gathered facts. The request is read-only, runs in an empty temporary directory
rather than the repository, uses the small model tier when `model_tiers` is
configured and sees only a bounded text of the facts. A reply that cites a
`#N` not in the facts is dropped. The summary is skipped, with the reason in a
`note:` line and the rest of the report unchanged, when the adapter cannot be
built or lacks read-only mode, the call fails, times out or is limited, or the
reply is empty. A reported usage record is shown as reported values, not a bill.

The summary is cached in `overview-OWNER-NAME.json` in the state directory for
`limits.overview_cache_seconds`; it is reused only while the gathered facts are
identical. `--refresh` ignores the cache and asks again. The cache file is the
only file the command writes, and only when a summary was produced.

## New ticket

```sh
uv run fugue new
uv run fugue new --suggest
uv run fugue new --resume ID
uv run fugue new --parent N --assignee LOGIN
```

`new` creates one ticket through a guided conversation. It needs
`github.project_owner` and `github.project_number`; outside a Git repository or
without those settings it prints an `error:` line and exits with 2 before any
GitHub or agent call. Nothing is created until you type `/create` and then
exactly `yes`.

Two starts exist. By default you describe an idea. With `--suggest` the analyst
proposes at most 5 candidates from the open tickets, unfinished runs and reported
usage totals; a candidate that cites a `#N` not in those facts is dropped, and
the one you pick prefills the draft. Before drafting, up to 5 open or closed
issues with similar words are listed so you can stop with `/quit` if the work
exists. Then `new` asks for the outcome, who benefits, the boundaries and the
Size (XS, S, M or L), and the analyst fills the remaining fields. Size XL (Epic
work) is refused.

The preview shows the five sections and every problem that blocks creation:
empty Summary, Scope or title, a Component count the Size does not allow
(exactly one for XS and S), allowed files missing, absolute or containing `..`,
a milestone, parent or blocker that does not exist, or a blocker that is
closed. The parent defaults to #1; `--parent N` overrides it. The assignee
defaults to the authenticated login; `--assignee` overrides it.

- XS and S: Analysis is `No analysis needed.`, Solution holds the decision and
  links the uploaded `<N>-solution-1.md` scope, and one Component is set.
- M: Summary and Scope are filled, Analysis and Solution stay `_Pending._` and
  Components stay unset; no scope is attached. L is created as a Question in the
  same way.
- Every ticket gets Status S0, the Size and the Priority. Every ticket gets a
  `<N>-conversation.md` conversation attachment with your verbatim turns, the
  final preview and the decision. `/create` states that it will be uploaded.
  Strings matching GitHub tokens, `sk-` keys, AWS access key ids and `Bearer`
  tokens are replaced with `[redacted]` in the draft and the attachment; other
  secrets are not detected, so do not type them.
- On success it prints the ticket URL and `next: fugue run N`. It never starts
  the run.

In the session, `/help`, `/show`, `/set FIELD TEXT`, `/skip`, `/save PATH`
(a transcript that never overwrites a file), `/create` and `/quit` are
available; other text answers the question or asks the analyst for a change.
A field you wrote with `/set` or an answer is yours: an analyst change to it is
ignored with `kept your wording for FIELD`. Each analyst call is read-only in
the repository, uses the analyst role's medium-size model, sees the draft, the
step and bounded facts rather than the whole history, and at most 20 calls are
made per session. A usage record is shown as reported values, not a bill. When
the analyst is unavailable, limited, times out, fails, lacks read-only mode or
structured output, or cites an unknown `#N`, the reason is printed and you
continue by hand.

The draft is saved after every step in `drafts/ID.json` in the state directory
with mode 0600 and holds only the draft. End of input or `/quit` saves it and
creates nothing; `fugue new --resume ID` continues. An unknown or unreadable id
exits with 2 naming the id. Creation is journalled: after an interruption,
`--resume ID` finds the issue by its marker and performs only the remaining
steps. If the attachment upload fails the ticket exists without a scope link, so
`fugue run` analyses the ticket in full when its Size rule says so (XS and S by default); otherwise it blocks with
`A scope attachment is required` until `fugue new --resume ID` completes it.

Exit codes: 0 created or ended without creating, 2 usage or an unknown draft,
4 a failure (the draft stays saved), 6 interrupted.

## Terminal output

On a terminal, output uses colour and a single run shows a live spinner with
the current stage. When output is piped or captured, or `TERM=dumb` is set, it is
plain text with one line per stage. Set `NO_COLOR` to turn colour off; meaning
is always in the text (`error:`, `warning:`, `next:`). `COLUMNS` sets the width;
tables wrap without cutting run ids or ticket numbers. A batch never uses the
spinner, and its lines keep their `[#N]` prefix.

The follow-up question in `fugue question` streams the answer as it arrives.
The terminal layer shows analyst replies as rendered Markdown with colour on
a terminal, or as plain text when output is piped, `NO_COLOR` is set,
`TERM=dumb` is set or the terminal is narrower than 60 columns.
The chat component also understands `/help` (list commands), `/save PATH`
(write the transcript to a new UTF-8 file; an existing file is never
overwritten) and `/quit`. End a line with a backslash to continue it on the
next line. End of input also ends a chat.

## Talk with agents during a run

Start `fugue work N` in an interactive terminal. Press `m` from the Ticket or a log page to open Talk with the conversation agent. To talk to a work agent, press `a` for the AI page, highlight the agent with Up or Down, then press `m`. Each connected work agent has its own conversation thread.

Talk shows your messages and each agent's replies in titled boxes, with replies drawn as Markdown. A tool action is a closed box naming the tool, added when the tool returns or when the turn ends without a result. Click it, or focus it with Tab and press Enter, to see its input and result, and again to close it. Very long input and results are cut, with a note saying how much was left out.

### Write, interrupt and hand back

| Key or command | What it does |
| --- | --- |
| Enter | Send the message. Empty messages are ignored. |
| Ctrl+J | Add a line to the draft. |
| Ctrl+T | Interrupt the current reply. Talk keeps and marks the partial reply and tells the agent about the interruption. |
| Ctrl+R or `/resume` | Hand a held work agent back to its step. |
| Ctrl+G or `/end` | End the conversation agent's thread, or leave a work agent's thread and return to the AI page. |
| Esc, then `r` | Open a waiting run question when Talk shows a notice. |

You can write while an agent replies. Waiting messages go together in the order you sent them when the reply ends or is interrupted. The conversation agent's questions appear in its thread. Choose an answer or write one in your own words. To answer by typing, open the question's thread in Talk and scroll through the full question, including any preview and choices, before starting your draft while the question is in view. Other drafts are queued as ordinary messages. An interrupted question is marked unanswered. If a flow opens Talk, the conversation agent speaks first and the flow waits for you to end the conversation.

To steer a busy work agent, open its thread and press Ctrl+T while it is replying. Once the agent is held, send your question or new direction. When you are done, press Ctrl+R or send `/resume` so it can carry on and give its full answer. Leaving the thread keeps the hold in place. The run waits at that step until you hand the agent back or close the screen, and held time does not count against the agent's time limit. The status line shows the current step and any held agents.

You can also send a busy work agent a message without interrupting. The step waits for the agent to answer all queued messages and give its full answer. For a follow-up after the step finishes, connect to the finished work agent in read-only mode. It can answer questions about its work until the screen closes. Conversation with a reviewer can affect the independence of the review, especially if you steer it toward a finding or verdict.

### What the conversation agent can do

- Read the ticket, run state, code, worktree and agents' visible replies and tool calls. Ask it about a work agent's progress to let that agent carry on undisturbed.
- Once the run has a pull request, list its review conversations and propose a reply as author or reviewer, a resolution, or a review. Each outward action is previewed and requires your explicit confirmation, with No as the default, even with `--auto`.
- Edit files in the prepared unit worktree at your request. If a step is running, the edit waits and the run holds before the next step. The conversation agent must commit its changes under the unit's commit rules before the run continues. The run stays held and lists any uncommitted conversation files.

The conversation agent cannot run shell commands, push, contact GitHub directly, answer the run's questions or send messages to work agents. After a run completes or fails, Talk is read-only.

### Change the remaining steps of a unit run

Tell the conversation agent what to change. Fugue checks the proposed list, shows the before and after, and asks for your confirmation even with `--auto`. If an affected step starts before you confirm, Fugue refuses the change. Confirmed changes update the checklist and apply only to this run.

- Only steps that have yet to start can change. The first four steps stay in order, and **Implement the change**, **Check the commits** and **Fix what failed** are required. You can repeat an existing step if its prerequisites come earlier. Removing the plan step requires a plan already on the ticket.
- You can remove a pending review, checks or status step. The preview explains which verification or status update you are dropping. Removing the push requires removing any pending review and checks as well.
- After the worktree is prepared, you can add a custom agent step with a title, instructions and read-only or write access. It appears on the AI page and you can steer it like other work agents. A custom command step takes a name and the full command, runs in the worktree with `work.command_timeout` (1800 seconds by default), and offers the usual fix if it fails. A command or a writing agent must come after implementation. The confirmation shows the full command and is required even with `--auto`.
- After the conversation agent commits changes, or after an added step that can write files, Fugue schedules another commit check before the next push. If pushes are enabled, Fugue adds another push when changes come after the final push or when a review or wait for pull request checks needs the new head sooner.

### Line-by-line mode and closing the screen

Line-by-line mode, including `--headless`, has no Talk page, work agent connections or step editing. A conversation opened by the flow uses prompts one turn at a time. Type `/end` to finish it. End of input or no terminal is treated as an unanswered question.

Press Esc to leave the writing box, then `q` to close the screen. Closing while a work agent is held stops the run and leaves any commits and uncommitted files in the worktree. Live threads and step changes end with the screen and are unavailable in the next invocation. When run recording is enabled, messages, replies, interrupts, tool actions with their input and results (cut when very long) and step changes stay in the local run record. Fugue never posts the conversation itself to the ticket.

## Continue a stopped unit run

Run `fugue work N` again on a unit that is `S3: In Implementation` or `S4: In Review` (`work.started_status` and `work.review_status`). Fugue asks `#N is <status>. Continue it?`, with No as the default. It is a decision, so `--auto` does not answer it. No stops the run and changes nothing. A unit at any other status than these and `S0: To Do` is refused.

Yes goes on from the implementation, without a new plan:

- The implementation agent works from the plan already on the ticket, and the run stops when there is none.
- The review findings still open on the pull request go to the implementation agent. On an M's pull request, only findings on files this unit's commits touch count for it, both here and after its review. A branch that was never pushed has no pull request and so no findings. The run checks the pull request again when it repeats the step that waits for its checks.
- The commit check and the review cover all of the unit's commits, including those of earlier runs. Commits of other units on the same M branch are left out.
- A local branch with commits that origin does not have is kept as it is, and the next push sends them. On an M branch this includes another unit's unpushed commits. A branch that has diverged from origin is refused, and so is a pushed branch whose worktree has uncommitted changes.

## Deliver with `fugue merge`

### Tickets and options

```sh
fugue merge N
```

Run this from the target repository for an M or a standalone unit. A standalone unit is an XS or S with no parent or with an Epic or L parent. If you give Fugue a unit of an M, it refuses and names the M to deliver.

Use `--project N` (`-p N`) to select the Project for this invocation. Otherwise, Fugue uses `GITHUB_PROJECT` or the Project saved with `fugue config set github.project N`. Use `--headless` for line-by-line progress, `--quiet` (`-q`) for only the final line of progress, and `--auto` to continue past step checkpoints automatically.

Fugue takes the branch lock. If a live run holds it, Fugue refuses delivery until that run finishes. If the lock was left by a run that is no longer running, Fugue asks whether to take it over, with Yes preselected. You answer this question even with `--auto`.

### Done checks

- For an M, Fugue checks the Status of its units. Open units and units closed as completed count and must have Status `S5: Done` on the Project. Units closed as not planned are skipped and stay as they are. An open unit you plan to drop still counts until you close it as not planned. Fugue refuses an M with no units to count.
- For a standalone unit, Fugue checks only the unit's own Status for `S5: Done` and reports its Status or why it could not read it. Any sub-issues stay as they are.

Closing a unit by hand does not mark it Done. If a counted unit is closed but lacks `S5: Done`, it still blocks delivery. Fugue reports `#N has units that are not S5: Done: ...` and lists each unfinished unit with its Status or why Fugue could not read it. Set the unit's Status on the Project and run the command again. Fugue also reports when no Project is set or when a ticket is missing from the Project.

Fugue also checks the Project, membership of the tickets it plans to close, and the required Status and Disposition fields and values before merging or updating any ticket. The refusal names the missing membership, field or value.

### Pull request

When Fugue pushes a unit, it links the pull request under **Development** on the M or standalone unit. A later push restores a missing link. If GitHub refuses the link, Fugue reports a warning and continues.

Fugue finds the pull request by the ticket type and number in the branch name, so it still finds it after the ticket is renamed. It locks the pull request's head branch too if it differs from the branch name derived from the current title. It uses the newest open pull request, or the most recently merged one if none is open. A pull request closed without merging does not count. If there is no open or merged match, delivery stops before any ticket changes.

An open pull request must be ready for review, free of conflicts and target `work.base_branch` or, if unset, the repository's default branch. If GitHub is still calculating whether it can merge, Fugue checks again a few times and leaves the final decision to GitHub at the merge attempt.

Fugue waits for checks on the head commit using `work.ci_timeout` and `work.ci_interval`. Failed checks or a timeout stop delivery before approval. If no checks appear within `work.ci_grace`, Fugue says so in the approval question.

### Approval, merge and closing

Fugue always asks you `Approve the merge?` before it attempts a merge, with No preselected. The question shows the pull request, base branch, full head commit SHA, check results, unresolved review conversations, tickets and their Dispositions, and any units left out.

`--auto`, `FUGUE_WORK_AUTO` and `work.auto` answer only the step checkpoints. You still have to answer the merge question yourself. Choose Yes to approve this head for this invocation. No or unavailable input leaves the pull request open.

On Yes, Fugue records the approved head and base in a pull request comment. It checks that the work is still Done, the counted units are the same and the pull request is still open at the approved head and base. It then requests a merge commit for that head. If GitHub refuses, Fugue reports the reason and closes nothing. If the result is unclear, Fugue reads the pull request again and proceeds only if it can confirm the merge commit merged the approved head into the base branch.

Before updating tickets, Fugue confirms the pull request merged into the base branch and rechecks that the work is still Done and the counted units are the same. It processes an M's counted units first with `Developed`, then the M with `Merged`. A standalone unit gets `Merged`.

With automatic closing enabled on GitHub, merging into the default branch closes the linked ticket. For an open ticket, Fugue sets the Disposition and `S5: Done`, then closes it as completed. If the ticket is already closed and has no Disposition, Fugue sets `S5: Done` first and the Disposition last. It keeps an existing Disposition on a closed ticket and leaves a standalone unit closed as not planned as it is. Branches, worktrees and Epic or L parents stay in place.

Set `work.unit_disposition` or `work.parent_disposition` to change the Dispositions used when closing tickets. Set `work.disposition_field`, `work.done_status` or `work.status_field` to use the corresponding names from your Project.

### Going on after a stop

Running `fugue merge N` again is safe. Fugue checks the current state and asks for fresh approval if it will attempt a merge.

- **Refusal.** Fix what the message names and run the command again. A refusal or answering No exits with code 1.
- **Conflict.** Resolve it on the pull request's branch, push and run the command again.
- **Merge made on GitHub.** Run the command again. The Done and closing checks still apply. Fugue then closes the tickets without a merge question.
- **Closing stopped partway through.** Fugue reports `Closing stopped at #N: <reason>. Closed: ... Left: ...`. Completed updates stay in place. Fix the reported problem and run the command again to finish the remaining updates.
- **Already delivered.** Fugue reports `#N is already delivered`.

## Work a Question

```sh
fugue work 47
```

Run this from the target repository with an interactive terminal for both input and output. Fugue names the reason and refuses to start before changing the Question if `--auto`, `--headless` or `--quiet` is enabled, including through settings, or if the full screen is unavailable. Another live run holding the ticket lock on this machine also blocks the run. Choose **Yes** to take over a stale ticket lock or to reopen a closed Question when asked. Both prompts default to **No**.

Talk opens automatically and the conversation agent speaks first. On a new Question it explains what it understood and asks about the first open point. Run the same command later to continue from the Question body, its recorded answers, the current idea file and decisions, experiment reports and M tickets. The opening reply summarises where the idea stands, progress on the M tickets and what is open. Each run starts a fresh conversation.

Discuss one point at a time, answer in your own words or ask a question. The agent can inspect code, read tickets, list open tickets and research public information as you talk. There is one conversation for the whole run, with no turn or question limit. Saving, creating M tickets and running experiments all leave Talk open.

### What gets written

Fugue previews changes to the ticket or its attachments. Choose the option for the write you want. Typing a note, including typing `yes`, leaves the proposal unapplied so you can discuss it and review a new preview. Interrupting or withdrawing a confirmation also leaves the proposal unapplied.

Three kinds of updates need no separate confirmation.

- **Status.** With a Project configured, Fugue moves the Question from To Do to In Analysis and advances it to Ready for Implementation when the first M is created. On normal exit, if this run moved it to In Analysis and created neither a new idea file nor an M, Fugue restores To Do if the Status is still In Analysis.
- **Answers about the idea.** Fugue records answered tool questions in the Question’s Details as you answer them. Confirmation responses and ordinary Talk messages stay out of this table.
- **Experiment reports.** The experiment prompt tells you that accepting it also authorises attaching its report to the Question, whatever the outcome.

### Save the idea

Ask to save whenever you want, or review a draft when the agent proposes saving a settled idea. Confirming attaches the next numbered `idea_<n>.md`. Earlier idea files stay intact and the highest number is current. Each file explains the idea, what changed and why, decisions in force, decisions replaced or dropped, what was learned and what is open. Decision IDs such as `C1` keep their original wording. Changing a decision gives the replacement a new ID.

On the Question, Analysis lists the idea files and what changed. Solution shows the decisions in force and a table of M tickets. Summary and Scope stay as written. If a newer idea file appears while you review a draft, Fugue shows the newer version so the agent can draft again. If a section covered by a preview changes, review the refreshed preview before confirming.

### Create M tickets and revisit decisions

Once a piece of the idea is solid, save the decisions it relies on. The agent checks existing M tickets for overlap, then shows the proposed title, issue type, full body, decision IDs, Builds on and blockers. Choose **Create** to open a Size M Feature, Bug or Maintenance sub-issue in To Do, with the Question’s milestone and assignees and no Component. The ticket cites the saved IDs under `Agreed in #47` for this example. The native parent link connects it to the Question. Reserve **Builds on** for other work the M depends on. When the M is analysed, its analysis receives the parent Question’s body and current idea file. If creation only partly succeeds, Fugue reports what exists and asks before retrying the remaining steps.

Tell the agent when you want to change or drop a decision. After you save the revised idea, Fugue lists M tickets that cite the replaced or dropped IDs, plus any other M tickets the agent identifies with a reason. Review one action at a time.

| M ticket state | Choices |
| --- | --- |
| Open, in To Do, with no units | Rewrite it after reviewing the before and after, or close it as not planned if the work was dropped. A rewrite resets Analysis and Solution and keeps Details. |
| In progress | Add a note, create a follow-up M with a Builds on reference to this M, or leave it as is. |
| Done or closed as completed | Create a new M with a Builds on reference to this M, or leave it as is. |
| Closed as not planned | Fugue lists the ticket for reference. |

A follow-up’s units wait until the M it builds on is closed. Choosing **Leave as is** records the decision on the Question. If work was interrupted, the next run raises open M tickets that still cite retired decisions and have no recorded decision to leave them as is.

You can also ask the agent to leave a note on another open ticket. Confirm the preview to add a dated entry under **Notes** in that ticket’s Details, with the idea, a brief judgment of how it might help or hurt, and the source Question number. Closed tickets and Epics are refused.

### Run an experiment

The experiment preview shows what Fugue would try, why it matters, the turn limit and the spend threshold. Fugue checks spend after each model call, so the last call can cross the threshold. The preview names the environment files, private keys and credential files identified in the last commit. Fugue copies example environment files only if they contain no values.

Choose **Run** to accept it as shown or **No** to decline. Submitting text through **Add to the experiment and run** accepts it with your addition. A message sent from the Talk composer goes to the agent as a note and starts nothing. The agent discusses the note and shows the preview again if you still want the experiment. Each proposal needs fresh acceptance, even if you ran the same experiment before.

Accepted experiments run one at a time in the background while you keep talking. Each starts in its own throwaway folder under the system temporary directory. Fugue copies files from the commit at HEAD when the experiment starts, leaving out secret files identified by the same rule as the preview. The copy has no Git remote. The sandbox can run commands, write inside the folder and install Python packages using a public PyPI relay. It blocks writes outside the folder, access to developer credentials and direct network access, including pushes and requests to GitHub. An experiment cannot start agents and its code is never merged. See [experiment settings](configuration.md#experiment-settings) and [Question run limitations](limitations.md#question-run-limitations).

Press **Ctrl+B** in Talk to see running and queued experiments. Select one to cancel it. Fugue attaches the report as `experiment_<n>.md`, with the outcome and any findings, even if the experiment fails, hits a limit or is cancelled through the screen. The report reaches the agent after the current reply and waits while a question is pending.

### End the conversation

Use `/end` or **Ctrl+G** to request a normal end. This interrupts an active reply. If you sent a message or answered a question since the last save, Talk stays open and offers **Save first**, **End without saving** or **Keep talking**. **Save first** opens the usual idea preview. The run proceeds toward ending after the save succeeds. If you decline the save or it fails, the conversation stays open.

If experiments are still running or queued, choose **Cancel experiments and end** or **Keep talking**. Fugue removes the temporary folders when the run ends and leaves the Question open. A crash or closing the screen skips this end check. See [Question run limitations](limitations.md#question-run-limitations).

## Select a solution

A Question with pending Analysis starts an interview with the analyst when you run `fugue question N`. Discuss
intent, users, boundaries, failure cases, constraints and code touched; the
analyst offers rough directions before writing Analysis options. When the
analyst has enough information, it can signal this with a marker on its own
final line. The marker is removed before the reply is shown or stored. After
the reply, an interactive terminal shows the confirmation prompt
`Start the analysis?`, defaulting to No. Yes finishes the interview, publishes
Analysis and opens the selection walkthrough; the interview record states
that `person and analyst` ended it. No continues the interview; the confirmation
prompt appears again only after another analyst signal.

`/proceed` remains an alias for ending the interview directly and publishing
Analysis. Without an interactive terminal, no confirmation prompt is shown;
use this alias to end the interview.
`/save PATH` saves the rendered conversation to a new file; `/quit`, end of input
or interrupt leaves the interview open without publishing or changing Status.
Run `fugue question N` again to continue with the earlier turns. At the turn
limit only `/proceed`, `/save` and `/quit` accept further input.

`fugue question N --automatic` uses a stand-in to answer from Summary, Scope,
GLOSSARY.md and the conversation only. Stand-in turns are labelled automatic.
This mode shows no prompts.
It proceeds to Analysis on the stand-in's request or the turn limit and stops
waiting for human selection. It never selects an option. Missing requirements,
consent, credentials, billing or merge approval require human input (exit 3);
continue with `fugue question N`. Provider failure exits 4, provider limiting 5,
and interruption 6. Invalid `--automatic` combinations (`--select`, a ticket
that is not a Question, or existing Analysis options) exit 2.

The private local interview record is stored at
`<state_dir>/interviews/<owner>__<name>__<N>.json` with mode 0600. Only a finished
conversation is uploaded as `<N>-conversation.md`, containing verbatim turns,
mode, finished date and who ended it, with known token patterns redacted. Details
links the verified attachment, marking automatic interviews. The whole interview
record and its usage are never uploaded. `fugue resume` directs unfinished
interviews back to `fugue question N`.

Browse a Question with existing Analysis options using the selection walkthrough:

```sh
uv run fugue question 47
```

During an interview, the analyst asks through interaction requests shown as
select prompts for one choice, checkbox prompts for multiple choices,
confirmation prompts for Yes or No, typed-answer prompts for free text and
information prompts for messages to acknowledge. In the prompt chooser, Up and
Down move between entries, Space toggles checkboxes, Enter accepts and Esc
cancels. Keys always work; mouse behaviour depends on the terminal and the
prompt library.

On an interactive terminal without `--select`, the selection walkthrough shows
a compact summary of the Analysis. Choose Show full analysis to read the full
Analysis. A choice prompt lists each option; when the Recommendation names
`Option N`, that option has a `(recommended)` badge and is the default. The menu
also offers Compare options, Ask a follow-up, Select an option and Quit.
Ctrl-C leaves the walkthrough.

Select an option opens a list of options, then a confirmation prompt naming
the chosen option, defaulting to No. After confirming, `Reason (optional):`
asks for a reason; Enter keeps the default reason. The decision is recorded
once. Declining or quitting records nothing. Only the recommended option has an
implementation scope when the Analysis is published. Selecting another option first asks
the analyst to scope it: the scope is uploaded, verified and linked in that option's block,
and only then is the selection recorded; if scoping or the upload fails, nothing is
recorded. After a recorded selection,
a child proposal is derived read-only from the selected scope, Analysis and
interview turns. Review its table of keys, titles, issue types, Sizes, priorities,
Components and blocked-by keys. The Question is the parent; its milestone and
first assignee are required. Missing fields or an unavailable analyst leave the
decision recorded and point to `fugue children FILE`, the manual TOML path.

The review menu offers Edit a child, Remove a child, Add a child, Confirm and
create, and Save and quit. Typed input accepts `e KEY FIELD TEXT`, `r KEY`, `a`,
`yes`, and `q`. List fields accept JSON arrays or items separated by `|`. Add
asks for a JSON object with `key`, `title`, `issue_type`, `size`, `priority`,
`components`, `summary`, `scope`, `agreed` and `blocked_by`. A child carries its outcome in
`summary`, its numbered scenarios in `scope` and the parent's decisions as constraints in
`agreed`; it has no scope file, because an S or XS child is analysed in full once it is ready. An
optional `scope_text` pins a hand-written scope instead: use `e KEY scope_text @PATH` to
set it from a file (pasted text is also accepted). Removing a child reports dropped blocked-by references.
Validation problems must be resolved before creation is offered.

Creation requires the literal `yes` in typed input or a confirmation defaulting
to No in the menu. Quitting, declining, Esc, Ctrl-C and end of input save the
proposal without creating children. Resume with `fugue question N`. Once
creation begins, the saved proposal is locked against edits; confirming it on
resume completes interrupted operations without duplicate children. Completed
proposals display their existing child numbers. Creation prints each key and
issue number, then `next: fugue run N` for the first ready child. `fugue children`
with a TOML file remains available as the manual path.

With piped input or output, `NO_COLOR`, `TERM=dumb`, a terminal narrower than
60 columns or a prompt library that cannot start, prompts fall back to numbered
lines. Type a number for a single choice or comma-separated numbers for
checkboxes. The walkthrough accepts typed commands: a number opens an option,
`c` compares, `a` asks a follow-up, `s N` selects and `q` quits. End of input ends
without changes.

Alternatively, `--select K --reason R --by B` records the decision without
any prompt. For a Question it ends with `next: fugue question N`; run that
command to review the child proposal:

```sh
uv run fugue question 47 --select 1 --reason 'This scope meets the requirements' --by developer
```

The same command selects the solution for an analysed XS, S, M or L ticket of any
issue type that has Analysis options, for example a Feature in
`waiting_for_selection`.

These are alternative ways to select. Check the proposed scope before recording
a choice. Human selection is the default; `resume` does not supply that decision.

`children` accepts a TOML child specification for a decided Question. Preview
before applying; even preview reads GitHub and requires its configuration:

```sh
uv run fugue children children.toml
uv run fugue children children.toml --apply
```

The second command creates children and their native relationships. Use a
prepared, validated child specification; the filename is an input file you
supply, not a file generated by these commands.

## An M Question answers itself

A Question whose Size analyses in full and selects by policy (M by default) needs no
interview. `fugue run N` or `fugue question N` on one does this in order:

1. Run the analysis, which checks the four triggers.
2. With no trigger fired, record the recommendation as selected by policy, with a comment
   saying so, and move the Question to S3. A fired trigger stops here with
   `waiting_for_selection`; choose with `fugue question N` as for any Question.
3. Ask the analyst for the children and create them at once, without a `yes`. The proposal
   is saved first; if it is invalid the run stops with the problem, and `fugue question N`
   shows the saved proposal for editing. Children already created are never duplicated.
4. `fugue run N` then goes on to run those children on the Question's feature branch.

Inside the run of its parent, an M Question with an open blocker is not answered yet: it waits until its sibling blockers are merged into the feature branch and its outside blockers are closed, and is reported as waiting for them; see [Analysis batches](#analysis-batches).

The Question needs a milestone and an assignee, as for any child proposal. An L Question is
never answered this way: it keeps its interview and its confirmation.

## Review, approval and merge

`fugue run` handles review, repair, approval and merge as stages of its own
workflow. For the separate delivery command, see
[Deliver with `fugue merge`](#deliver-with-fugue-merge).
`fugue run N` reviews the pull request head, repairs accepted blocking
findings within the configured repair limit, waits for CI and then stops at the
merge approval. A blocking finding blocks merge; a non-blocking finding does
not. Changed code is verified and reviewed again on its new head.

Merge approval is bound to the exact head commit SHA. A new commit, including
conflict resolution, invalidates it, so the run asks again for the new head.
Waiting is not consent: the run exits with code 7 and prints the approval it
needs, and approval stays a decision of the developer.

For a single ticket the run waits at `waiting_for_merge_approval`. Record the
approval with the command the run prints (a reason is required and must be a
decision you can substantiate; `--by` defaults to the OS user), then run the
ticket again. The run merges the approved head and closes the ticket subject to
workflow checks. Parents wait for closed children.

The earlier review, decision and approval commands remain only as
deprecated aliases until 0.4.0. Do not use them as the normal way to review,
decide or approve.

## Run a Question or Epic on a feature branch

```sh
uv run fugue run 32
uv run fugue run 32 --authorise
```

When ticket 32 is a Question or an Epic, `run` works its open children on one
[feature branch](../../GLOSSARY.md#feature-branch) and delivers them to
`develop` with a single
[feature pull request](../../GLOSSARY.md#feature-pull-request).

1. The run creates `feature/32-<slug of the title>` from the current head of
   `develop` and pushes it. Running the parent again reuses the branch, and an
   existing branch of that name on `origin` is reused too.
2. Each child gets its own worktree and branch, started from the current head
   of the feature branch, so it already holds every child merged before it. Its
   pull request targets the feature branch, not `develop`. The implementation follows the project's
   agent instructions, and the review and CI checks follow the single-ticket flow.
3. When a child is green and reviewed (every finding decided), its pull request
   is merged into the feature branch with a merge commit: an
   [integration merge](../../GLOSSARY.md#integration-merge). Only then do the
   children it blocks become ready.
4. A child is ready when every open blocker that is a child of the same parent
   is merged into the feature branch. A child blocked by two siblings waits
   until both are merged. A blocker that is not a child of this parent and is
   still open blocks the child with a problem; a closed or Done blocker never
   blocks.
5. When every child is merged, the run opens the feature pull request from the
   feature branch to `develop`, titled in the parent's commit subject format
   (for example `Question[#32]: Deliver the feature`), listing each merged
   child and its pull request, with `Closes #N` for each child. It waits for
   green CI on the feature head and stops at `waiting_for_merge_approval`.

For example, child 33 has no blocker and children 34 and 45 are both blocked
only by 33. Child 33 runs first and is merged into the feature branch; then 34
and 45 both start from the feature head, which holds 33.

### Parallel children

`limits.parallel_children` (default 1) is the most children worked at once.
With 1 the children run one at a time. A child starts only after its open
blockers; among the children that are ready, the one with the most urgent
Priority (Urgent, High, Medium, Low) starts first, and ties go to the lower
ticket number. A blocker does not take on the Priority of the children that wait
for it. With 2 in the example, 34 and 45 run together. Integration merges are
made one at a time. When a sibling was merged first, the later child's branch
is no longer up to date with the feature branch: the run merges the feature
branch into it with a merge commit (not a rebase, so the reviewed commits keep
their identity), pushes, and then reviews and checks CI again on
the new head before it merges that child. A merge conflict stops that child at
`blocked` with a problem naming the branch and its worktree; resolve the merge
there, commit it and run the parent again. The other children continue.

A child that fails, is blocked or waits for a decision stops only the children
that depend on it; independent children still finish. The run ends when no
further child can start and prints every child's state: merged into the
feature branch, its run state with a `next:` line, or not started with the
blockers it waits for. A Question child without an answer, or a child of any Size
whose analysis parked it without a selected solution, is such a stop: answer it with `fugue question N`,
then run the parent again. Running again after an interruption continues each
child where it stopped and never creates a second branch, pull request or
merge.

### Analysis batches

A child is analysed only when it is ready: every sibling blocker is merged into the feature branch and every outside blocker is closed. Nothing is analysed on code that does not exist yet, so a blocked child, or a blocked M Question, waits and is reported as waiting for its blockers, and is analysed in a later step of the run, or a later run, once they are merged.

The ready S and XS children that have no selected solution are analysed together in an [analysis batch](../../GLOSSARY.md#analysis-batch): one analyst call for up to `limits.analysis_batch_size` (default 5) children, taken by Priority (Urgent, High, Medium, Low), then ticket number. More ready children form further batches, and children that merges make ready form the next batch. Each child gets its own complete analysis, of the same shape and depth as an M's, because no review follows S and XS. Each child's result is checked on its own: a child whose analysis is missing or invalid is analysed again alone, and the others are kept. Usage is recorded once for the batch call, on the run of its first child.

Each child is then published on its own ticket: Analysis and Solution inline, the `<N>-code-findings.md` and scope attachments and the four trigger checks. With no trigger fired, the recommendation is selected by policy and the child is implemented from its selected scope, like an M but without review; its Status goes S0 -> S1 -> S3 -> S4 -> S5. A fired trigger parks only that child at `waiting_for_selection`; the rest of the batch goes on. M and L children are never batched: each is analysed by its own agent when it is ready. A lone `fugue run N` on one S or XS ticket is a batch of one.

### Approvals

Each integration merge needs a merge approval bound to the child pull
request's exact head SHA. Without `--authorise` the run stops each green,
reviewed child at `waiting_for_merge_approval` and prints the command to record
the approval: `fugue approval record RUN --reason 'reason text'`, then
`fugue run 32` again. The next run merges the approved child into the feature
branch and continues with the children it unblocks. A new commit on the child,
including the merge of a moved feature branch, voids the approval and the run
asks again.

`--authorise` is your explicit consent, for that invocation only, to let the
run record those approvals itself and make each integration merge as soon as a
child is green and reviewed, each at its exact head SHA. The approvals record
the authorising identity (`--by`, default the OS user) and the reason
`authorised for this run`.

The feature pull request is never covered by `--authorise`. When its checks pass,
the run stops at `waiting_for_merge_approval` with the run id of the
feature pull request. Record your approval of its exact head with
`fugue approval record RUN --reason 'reason text'` and run `fugue run 32`
again: the run merges the feature pull request into `develop` with a merge
commit, then closes each child with `Disposition: Merged` and `S5: Done`,
comments on it, and removes the worktrees and the child and feature branches.
Children stay open until then, because GitHub closes issues only for merges
into the default branch; the run store records which children are merged into
the feature branch. The parent closes under the existing rules once its
children are closed; the run does not close it. `fugue resume` on a child or
feature pull request run points back to
`fugue run 32`.

## Recover and measure

`fugue report sizes` shows, per run, the Size it started with, the Size it was re-sized to (if any), whether the developer or the Size rule selected the solution, how many repairs and review rounds it needed, and its state. Use it to see whether the Size boundaries save work: many re-sizes from S, or many repairs on M, mean a boundary is in the wrong place.

```sh
uv run fugue resume 1
uv run fugue report usage --by role
uv run fugue report usage --by provider --ticket 47
uv run fugue report usage --by run
uv run fugue report usage --by ticket
uv run fugue report timing
uv run fugue report timing 1
```

`resume` continues the same run from its last unfinished stage. Fugue can
reconcile recorded operation intents with external state after interruption,
reusing existing objects. Preserve the state directory and inspect the problem
before retrying. Resume does not grant solution selection or merge approval.

Usage records contain reported tokens, elapsed time and, where available, cost
estimates. `n/a` means the provider did not report the value. Estimates are never
a bill. `report timing` reports stage attempt durations in seconds; an unfinished attempt
shows `n/a`. See [limitations](limitations.md) for recovery advice.

## Exit codes

The CLI maps run outcomes to these codes:

| Code | Meaning |
| --- | --- |
| `0` | Command completed normally, including a completed run or a run waiting for CI |
| `2` | Usage, configuration or input error, including an unknown run id |
| `3` | Run blocked; inspect reported problems and supply the missing prerequisite or decision |
| `4` | Run failed or an execution error occurred |
| `5` | Run provider-limited |
| `6` | Run interrupted |
| `7` | Run waiting for an answer (`waiting_for_selection`), a decision (`waiting_for_decision`) or merge approval (`waiting_for_merge_approval`) |

For several tickets the highest-precedence code applies: interrupted (6), then
failed or error (4), provider-limited (5), blocked, skipped or lock-conflicted (3),
then waiting for an answer, a decision or merge approval (7), otherwise 0.
Code 7 also applies when continuing a run with `resume`, and when a run of a
Question or Epic waits for an answer, a decision or a merge approval of a child
or of the feature pull request. A parent run reports the most severe state of
its unfinished children: failed, provider-limited, blocked, then waiting.

An exit code of zero alone does not mean the ticket was merged or that the run
completed. Check the printed state and `report runs`.
