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

The unit flow has these steps:

1. Read the ticket, and the project's fields for it. A closed ticket is refused, and so is one whose status is not `S0: To Do`. Its Size must be XS or S (it is asked when missing). A ticket that an open ticket blocks is refused, except when the blocker is a unit of the same M and is `S5: Done`: its commits are already on the M's branch, although it stays open until the M is merged.
2. Check the parent. A unit may have none: it is then its own delivery, with its own branch, lock and pull request. A parent must be a Feature, Bug or Maintenance, and it must be open. When the M says `Builds on #N` and #N is still open, the run is refused until #N is closed, because the M's code would be missing from the base branch.
3. Lock the branch. The lock is a file in Git's own folder, so it never shows as a change. A branch worked by a live run is refused. A lock left by a run that is gone is taken over only when the developer says yes.
4. Prepare the branch and the worktree, for the M: `<type>/<M>-<slug>`, or for a unit with no M, its own: `<unit type>/<N>-<slug>`. Fugue fetches the branch from origin. When it exists there and the worktree exists, the worktree is reset to it. When the worktree is missing it is created from it. When the branch is not on origin it is created from the base branch. A worktree with uncommitted changes, or a branch with commits origin does not have, is refused, so nothing local is lost.
5. The stages. XS goes through: start the analysis (S1), plan, mark ready (S2), start the implementation (S3), implement, check the commits, gate, push, wait for the checks, mark done (S5). S adds start the review (S4) and review after the push. Plan, implementation and review are done by the unit's agents (`UnitAgents`). With no agent set the plan and the review are skipped, and the implementation stops the run, because nothing could change. Because the run asks before each step, it can be stopped at S2 to read the plan.
   - **Start the analysis.** The unit moves to S1. Its M, when it has one and it is at S2, moves to S3, so a first unit marks the M as in implementation. An M at any other status is left as it is, and a failure to move it is a warning.
   - **Implement.** The agent changes the code and commits it in the worktree. It may make several commits.
   - **Check the commits.** Fugue looks at the commits made since the run began (`base_head`). With no commit and nothing changed, the unit has failed and the run stops. Each message must follow the commit rules. Uncommitted files go back to the agent, which checks they are leftovers and deletes them, or commits what belongs. The history before the run must be intact (no reset or rebase past it), or the run stops. A wrong commit goes back to the agent, up to three times, then the run stops.
   - **Gate.** The checks run in the worktree. A failure sends the unit back to the implementation with the results; the commits stay and nothing is pushed.
   - **Push.** The branch is pushed (never forced; a rejected push is an error). The M's pull request is opened ready for review, titled after the M, on the first push. Later units are added to its `## Units` list. A failure to update the list is a warning. A unit with no M gets its own pull request, titled `<unit type>[#<N>]: <title>`, with no list.
   - **Review (S).** The reviewer reads the unit's commits, from the head before the run to now. A blocking finding sends the unit back to the implementation (S3).
   - **Checks.** Fugue waits for the pull request's checks on the pushed commit (`work.ci_timeout`, `work.ci_interval`). When none appear within `work.ci_grace` seconds the repository is taken to have none, with a warning. A failed check sends the unit back to the implementation.
   - **Done.** When the checks pass the unit moves to S5 and the run ends. The unit stays open, with no Disposition. A unit never merges anything: the pull request belongs to the M.
   - **Going back.** A failed gate, a blocking review or failed checks all ask "Continue with fixing?" with Yes, No or a note for the agent. No stops the run with everything kept. There is no fixed number of rounds. The question is asked even with `--auto`, because it is a decision.
6. Finish, and let go of the lock.

**Agreed.** The L and M flows below, and the agents of the unit flow.

**Open.** Merging the M's pull request, and closing the M and its units with their Disposition (`Developed` for a unit under an M, `Merged` for the M and for a unit that stands alone). The actions exist (`MergePullRequest`, `CloseDeveloped`, `UnitsLeft`) and are tried, but no flow uses them yet: it is not a unit's job.

## Before every step: the checkpoint

**Built.** Before each step except the first, the run asks "Continue with X?" (yes by default). The question is tagged as a permission.

- A **no** stops the run. The run is Stopped and not Finished. The same question is held back quietly, and the developer brings it up with `r` and can say no again as often as they like. A yes goes on. The status bar says "Stopped" and "press r to continue".
- `--auto` answers permission questions by itself with their default, says so ("yes (automatic)") and records it as automatic. Other questions are still asked.
- A terminal prompt cannot hold a question for later, so with `--headless` a no ends the process, the run stays Stopped, and running the command again continues, because every step is safe to repeat.

See [the interface](interface.md#run-states).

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

## The S flow and the XS flow: a unit

**Agreed, not built.** For a Task, a Test or a Documentation. Always automatic.

```mermaid
flowchart TD
    A[Read the ticket] --> B[Move the status]
    B --> C[Open the owner's worktree, take its lock]
    C --> D[Plan agent reads the logic]
    D --> E{Fits the logic?}
    E -- no --> F[Promote and stop]
    E -- yes --> G[Implementation agent]
    G --> H[Gate]
    H -- fails --> G
    H -- passes --> I{S?}
    I -- yes --> J[Reviewer]
    J -- blocking --> G
    J -- clean --> K[Commit and push]
    I -- no --> K
```

1. Read the ticket. A ticket with no parent is worked as its own delivery.
2. Move the status.
3. Open the worktree of the M, or of the unit itself when it has no M. Units of one M run one at a time, so a lock is taken. Units of different Ms can run in parallel.
4. Plan. The plan agent reads the ticket and the logic it cites and writes the plan. It may promote the ticket (XS to S, S to M) and stop.
5. Implement. The implementation agent works on the M's branch and leaves uncommitted changes.
6. Gate. The configured checks run, every one even after a failure, and the output streams to the STDOUT and STDERR windows. A failure goes back to the implementer with the failing output, and the gate runs again. **Open.** The limit on repair rounds. In the earlier docs, reaching the repair limit re-sized an S to an M.
7. Review (S only). The reviewer reads the unit's own commits. A blocking finding goes back to the implementer, then the gate, then the review again, with no limit on rounds. A non-blocking one is filed. See [Review and follow-ups](review-and-follow-ups.md).
8. Commit and push. See [commit rules](branches-and-commits.md#commits).
9. Status, and the closing of the unit's ticket. **Open.**

**Built.** The gate step and its parts in the checklist. Everything else in this flow is not built.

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

## Run records

**Built.** Every event of a run is stamped with the run id and the flow, and appended to `.fugue/runs/<run id>.jsonl` in the repository. Questions and their answers are recorded, with an automatic answer marked. The folder can be moved with `work.runs_dir` and recording turned off with `work.record_runs`.

**Open.** Nothing reads the records back yet, so a run cannot be listed with its state or resumed from the step where it stopped. Today a rerun repeats every step, which is safe but wasteful for agent steps.
