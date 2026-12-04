# Flows

`fugue work N` works one ticket. It reads the ticket's type, picks the flow for its tier, and runs it. The developer's words: "fugue work is still a SINGLE TICKET, we wont encapsulate multiple right now, thats a different command".

The flows are pydantic-graph graphs of class nodes. Each step reports `StepStarted` and `StepFinished`, and the checklist shows the steps ahead from the start.

## What is built today

**Built.** `fugue work N` reads the ticket's type and picks the flow (`core/work/route.py`):

| Type | Tier | Flow |
| --- | --- | --- |
| Epic | XL | Refused: an Epic is not worked. |
| Question, Incident | L | Stops with "not built yet". |
| Feature, Bug, Maintenance | M | The M flow. |
| Task, Test, Documentation | S, XS | The unit flow. |

A ticket with no type, or a type with no flow, is refused with a message that says so.

The unit flow starts with this default schedule. The developer can change pending steps during the run as described in [Changing a unit's steps](#changing-a-units-steps).

1. Read the ticket, and the project's fields for it. A closed ticket is refused. A ticket that is `S0: To Do` is started. One that is `S3: In Implementation` or `S4: In Review` can be continued: after the checks of this step, Fugue asks "#N is <status>. Continue it?" (default no, and `--auto` does not answer it), and No stops the run with nothing changed. Any other status is refused. Its Size must be XS or S (it is asked when missing). A ticket that an open ticket blocks is refused, except when the blocker is a unit of the same M and is `S5: Done`: its commits are already on the M's branch, although it stays open until the M is merged.
2. Check the parent. A unit may have none: it is then its own delivery, with its own branch, lock and pull request. A parent must be a Feature, Bug or Maintenance, and it must be open. When the M says `Builds on #N` and #N is still open, the run is refused until #N is closed, because the M's code would be missing from the base branch.
3. Lock the branch. The lock is a file in Git's own folder, so it never shows as a change. A branch worked by a live run is refused. A lock left by a run that is gone is taken over only when the developer says yes.
4. Prepare the branch and the worktree, for the M: `<type>/<M>-<slug>`, or for a unit with no M, its own: `<unit type>/<N>-<slug>`. Fugue fetches the branch from origin. When it exists there and the worktree exists, the worktree is reset to it. When the worktree is missing it is created from it. When the branch is not on origin it is created from the base branch. A worktree with uncommitted changes, or a branch with commits origin does not have, is refused, so nothing local is lost. A continued run keeps a local branch that only has commits on top of origin's, and still refuses one that has diverged.
5. The stages. XS goes through: start the analysis (S1), plan, mark ready (S2), start the implementation (S3), implement, check the commits, gate, push, wait for the checks, mark done (S5). S adds start the review (S4) and review after the push. Plan, implementation and review are done by the unit's agents (`UnitAgents`). With no agent set the plan and the review are skipped, and the implementation stops the run, because nothing could change. Because the run asks before each step, it can be stopped at S2 to read the plan. A continued run starts at "start the implementation" (S3): it uses the plan on the ticket, and the implementation agent is given the review findings still open on the pull request.
   - **Start the analysis.** The unit moves to S1. Its M, when it has one and it is at S2, moves to S3, so a first unit marks the M as in implementation. An M at any other status is left as it is, and a failure to move it is a warning.
   - **Implement.** The agent changes the code and commits it in the worktree. It may make several commits.
   - **Check the commits.** Fugue looks at the commits made since the run began (`base_head`). In a continued run `base_head` is the commit before the unit's first commit on the branch, so the commits of earlier runs are checked too; merges and, on an M's branch, commits tagged for another ticket are left out. With no commit and nothing changed, the unit has failed and the run stops. Each message must follow the commit rules. The implementation agent checks its uncommitted files and commits the work or deletes leftovers. Pending conversation edits hold the run before this check. The history before the run must be intact, or the run stops. Each scheduled commit check sends problems back to the agent and stops the run on its third consecutive failure.
   - **Gate.** The checks run in the worktree. A failure sends the unit back to the implementation with the results; the commits stay and nothing is pushed.
   - **Push.** The branch is pushed (never forced; a rejected push is an error). The M's pull request is opened ready for review, titled after the M, on the first push. Later units are added to its `## Units` list. A failure to update the list is a warning. A unit with no M gets its own pull request, titled `<unit type>[#<N>]: <title>`, with no list.
   - **Review (S).** The reviewer reads the unit's commits, from `base_head` to now. In a continued run this covers earlier runs, and when other commits lie in that range the reviewer is given the patches of the unit's commits only. A blocking finding sends the unit back to the implementation (S3).
   - **Checks.** Fugue waits for the pull request's checks on the pushed commit, the head of the branch (`work.ci_timeout`, `work.ci_interval`). When none appear within `work.ci_grace` seconds the repository is taken to have none, with a warning. A failed check sends the unit back to the implementation.
   - **Done.** When the checks pass the unit moves to S5 and the run ends. The unit stays open, with no Disposition. A unit never merges anything: the pull request belongs to the M.
   - **Going back.** A failed gate, a blocking review or failed checks all ask "Continue with fixing?" with Yes, No or a note for the agent. No stops the run with everything kept. There is no fixed number of rounds. The question is asked even with `--auto`, because it is a decision.
6. Finish, and let go of the lock.

**Agreed.** The L flow below.

**Open.** Merging the M's pull request, and closing the M and its units with their Disposition (`Developed` for a unit under an M, `Merged` for the M and for a unit that stands alone). The actions exist (`MergePullRequest`, `CloseDeveloped`, `UnitsLeft`) and are tried, but no flow uses them yet: it is not a unit's job.

## Before every step: the checkpoint

**Built.** Before each step except the first, the run asks "Continue with X?" (yes by default). The question is tagged as a permission.

- A **no** stops the run. The run is Stopped and not Finished. The same question is held back quietly, and the developer brings it up with `r` and can say no again as often as they like. A yes goes on. The status bar says "Stopped" and "press r to continue".
- `--auto` answers permission questions by itself with their default, says so ("yes (automatic)") and records it as automatic. Other questions are still asked.
- A terminal prompt cannot hold a question for later, so with `--headless` a no ends the process and leaves the run Stopped. Another invocation starts a new run and checks the worktree again.

See [the interface](interface.md#run-states).

## Opening a conversation from a flow

**Built.** From a flow step, call `await ctx.deps.converse("Discuss the trade-offs before drafting the proposed changes.")`. `FlowDeps.converse(purpose)` requires an active run. Core opens or reuses that run's conversation agent, reports `ConversationOpened` with the purpose and gives the agent the first turn. The step awaits the developer ending the thread with `/end` or its screen shortcut. The ready tool is offered when the flow opens a new thread. Its answer goes to the agent, while ending the thread releases the flow.

The screen sends replies and answers directly to the thread. In line-by-line mode the reporter converts each reply or question into a free-text prompt in turn. End of input or no terminal input stops the flow as an unanswered question. Existing M and unit flow questions keep their content, choices and defaults.

The run waits for a conversation in three cases. A developer has held a work agent, pending conversation file changes hold the run between steps, or the flow itself has opened a conversation. A developer-opened read-only conversation can run alongside the flow. A request to edit files from a flow-opened conversation inside a running step is refused because the step is waiting for the conversation to end.

## The L flow: interview

**Agreed, not built.** For a Question or an Incident.

```mermaid
flowchart TD
    A[Read the ticket] --> B[Move the status]
    B --> C[Interview with the developer]
    C --> D{Developer confirms ready?}
    D -- no --> C
    D -- yes --> E[Write the decisions as constraints]
    E --> F[Preview: apply to the ticket?]
    F --> G[Propose M tickets]
    G --> H{Confirm the list?}
    H -- yes --> I[Create the M tickets]
```

1. Read the ticket and its project fields.
2. Interview. The agent uses the question tools. It offers three to five directions and signals readiness. The developer confirms with "Start the analysis?" (default no), or keeps talking. Respect a turn limit if one is set (the old Fugue used 10).
3. Write the decisions as constraints with ids.
4. **Preview.** A floating window shows the Question response. On yes it is applied to the ticket, the conversation record is attached, and the ticket is refetched into the Ticket window.
5. The Delegator (agreed, not built) proposes the M tickets as a table: title, type (Feature, Bug or Maintenance), one line of outcome, the logic it builds on, the constraints it carries, order. This table is not uploaded to the ticket.
6. The developer confirms the list. Creating tickets is an outward action.
7. Create the M tickets, each citing `Agreed in #<L>: C..`.

**Open.** Whether the created M tickets get the L as a native parent. A natural reading is yes, since the L created them. The L's own status and closing are not decided.

## The M flow: logic

**Built.** For a Feature, a Bug or a Maintenance. It ends at S2 and creates no branch and no worktree: the first unit creates the branch (see [Branches, commits and pull requests](branches-and-commits.md)).

```mermaid
flowchart TD
    A[Read the ticket] --> B{Has units already?}
    B -- yes --> X1[Stop: refuse]
    B -- no --> C[Read the Builds on tickets]
    C --> D{All readable?}
    D -- no --> X2[Stop: name the ticket]
    D -- yes --> E[Status S1]
    E --> F[Analysis agent writes versions, may ask]
    F --> G[Attach logic_1..N, write the Analysis]
    G --> H{Developer decides}
    H -- picks --> I{Accept?}
    H -- idea or note --> J[Agent writes the next version]
    J --> G
    H -- stop --> X3[Stop: status S0]
    I -- no --> H
    I -- yes --> K[Write the Solution]
    K --> L[Delegator proposes the units]
    L --> M{Confirmed?}
    M -- no --> X4[Stop: status S0]
    M -- yes --> N[Create the units, status S2]
```

1. Read the ticket and its project fields. Refuse a ticket that is not a Feature, Bug or Maintenance, is not at S0, is blocked, or already has units. Read the tickets it names under `Builds on`: one that cannot be read stops the run and is named. These bodies, with the M's, are all the analysis agent is given.
2. Move the M to S1.
3. **Write the versions.** The analysis agent reads the M, the tickets it builds on and the code, and writes two to four complete versions of the logic. Each is attached to the M as `logic_<n>.md`, numbered after the files already there and never reusing a number. The Analysis section holds the decision and a comparison table that links each file. The Solution is untouched. The agent has no tool to search tickets.
4. **Choose a version.** The developer picks a file (the recommended one is preselected), gives another idea, gives a note on a version, or stops. An idea or a note is written by the agent as a new numbered file and the Analysis is written again; an earlier file is never overwritten. A picked version is shown and accepted or not. There is no limit on the rounds, and `--auto` never answers these questions. Stopping keeps the files and puts the M back to S0.
5. **Write the Solution.** The accepted version's flow, rules, edge and failure cases and constraints are copied into the Solution, with the constraints as one numbered list. The files stay attached as the record of what was offered. The unit flow reads the logic from the Solution and never from a file.
6. **Propose the units.** The Delegator splits the Solution into units: a type, a size (XS or S), one aspect, the constraints each carries by number, what it depends on and a Component, and a ticket body in the unit template. The answer is checked before it is shown: its template, the constraints it cites and the order of its dependencies.
7. **Create the units.** The developer confirms the list. The question is a permission, so `--auto` approves it and says so. On yes each unit is created in order as a sub-issue of the M, with its type, the M's milestone and assignees, its blockers, its Size, its Component and Status To Do. A Units table with their numbers is added to the Solution. A failure half way stops the run and names the units that exist; nothing is retried and the developer finishes by hand. On no, the run stops with the Solution on the ticket and the M back at S0.
8. Move the M to S2.

**The feedback loop.** The analysis agent has the question tools. It asks one question at a time, only about a point that changes the logic and that the ticket cannot settle, with its reason and its own suggestion. There is no limit on the questions, and they are asked also with `--auto`. Each question and answer is added to the Questions and answers table in the M's Details. The Delegator has no question tool and asks nothing.

**Open.** What happens to an M left in S1 when the process is killed and not stopped by a question. Files from an earlier run stay attached and a later run continues their numbering.

## Changing a unit's steps

**Built.** The conversation agent reads the schedule with `read_unit_steps` and proposes the full replacement with `propose_unit_steps`. `UnitStepChanges` validates it through `UnitStepList`, previews the before and after lists, shows the entire text of any custom command and names the checks, status updates or pushes being removed. The developer must explicitly confirm, including with `--auto`.

- Core refuses changes to started positions, including the step currently running. The first four steps stay in order. Implementation and commit checking are required, and “Fix what failed” stays last as the conditional repair step.
- Core refuses unknown steps and any list missing a prerequisite in order. Planning can be removed only if a plan already exists on the ticket. Commit checking follows the last implementation. Review and CI checks need an earlier push. Removing the remaining pushes also requires removing pending reviews and CI checks.
- Existing stages can be repeated when their prerequisites are met. The outline numbers repeated display names such as “Run the gate 2”.
- A custom agent step has a title, an instruction and read-only or write access. It runs after worktree preparation and, if it can write, after implementation. It appears in AI as a work agent and can be steered. Its answer is displayed, and an agent error fails the step.
- A custom command step has a name and a command. It runs after worktree preparation and implementation, with the gate runner and its timeout. Failure, including an unavailable command or a timeout, uses the existing “Continue with fixing?” question. If the developer continues, the repair returns to implementation and the step runs again.
- Core revalidates the whole list after confirmation. A proposal that would change a step that started in the meantime is refused without applying any part. An identical proposal reports that there is nothing to change. On success `UnitStepsChanged` updates the checklist and local record with the current run's schedule. If the next step changes at a pause, core withdraws the stale question and asks again with the new step and the same choices and default. The schedule is scoped to the run.

### Verification before a push

Implementation, write-access custom agent steps, custom commands and commits from the conversation agent make verification due. Core adds any missing commit check and, when still enabled, gate before the next push. When delivery remains enabled, core adds a push if a pending review or CI wait would otherwise use an older head, or if the change follows the final push. A repair respects confirmed removal of the gate or delivery. Added verification is shown in the checklist and recorded with the revised schedule.

### The gate

**Built.** The gate is a table of checks, a name and a command each, run in the worktree in order. It is set with `fugue config set work.gate '<json>'`, a `[work.gate]` table, or `FUGUE_WORK_GATE`. `work.gate_timeout` bounds one check (30 minutes by default). Every check runs even after one fails, so the result names everything wrong at once. A check that is not found counts as failed, a check that times out is stopped and failed, and the run stops with the failed checks named. Each check is a part of the step in the checklist. With no checks set the step says so and goes on.

## Previews, selections and what needs the developer

| Moment | Control | Automatic with `--auto`? |
| --- | --- | --- |
| Continue with the next step | yes or no | yes (a permission) |
| Pick an L's direction | ask, with Other | no |
| Pick an M's version | ask, with Other | no (a decision) |
| Approve an analysis preview | yes or no, with the preview as the body | **Open** |
| Confirm the list of tickets to create | form or table | **Open** |
| Missing Size | pick | no |
| Review follow-ups to file | yes or no | yes, to be tagged a permission |
| Apply a Talk step change, including a custom command | before and after lists and explicit confirmation | no |
| Send a Talk pull request reply, resolution or review | action preview and explicit confirmation, default No | no |

## Run records

**Built.** Every event of a run is stamped with the run id and the flow, and appended to `.fugue/runs/<run id>.jsonl` in the repository when recording is enabled. The record includes questions and answers, Talk messages and replies, interruptions, tool actions with their input and results, worktree changes and revised step lists. Automatic run answers are marked. The folder can be moved with `work.runs_dir` and recording turned off with `work.record_runs`. Conversations stay local and a new invocation starts with fresh threads and the default schedule.

**Open.** The `fugue work` record does not restore a stopped run from its last step.
