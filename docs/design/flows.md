# Flows

`fugue work N` works one ticket. It reads the ticket's type, picks the flow for its tier, and runs it. The developer's words: "fugue work is still a SINGLE TICKET, we wont encapsulate multiple right now, thats a different command".

The flows are pydantic-graph graphs of class nodes. Each step reports `StepStarted` and `StepFinished`, and the checklist shows the steps ahead from the start.

## What is built today

**Built.** `fugue work N` reads the ticket's type and picks the flow (`core/work/route.py`):

| Type | Tier | Flow |
| --- | --- | --- |
| Epic | XL | Refused: an Epic is not worked. |
| Question | L | The [Question flow](#the-question-flow). |
| Incident | L | Stops with "not built yet". |
| Feature, Bug, Maintenance | M | The M flow. |
| Task, Test, Documentation | S, XS | The unit flow. |

A ticket with no type, or a type with no flow, is refused with a message that says so.

The unit flow starts with this default schedule. The developer can change pending steps during the run as described in [Changing a unit's steps](#changing-a-units-steps).

1. Read the ticket, and the project's fields for it. A closed ticket is refused. A ticket that is `S0: To Do` is started. One that is `S3: In Implementation` or `S4: In Review` can be continued: after the checks of this step, Fugue asks "#N is <status>. Continue it?" (default no, and `--auto` does not answer it), and No stops the run with nothing changed. Any other status is refused. Its Size must be XS or S (it is asked when missing). A ticket that an open ticket blocks is refused, except when the blocker is a unit of the same M and is `S5: Done`: its commits are already on the M's branch, although it stays open until the M is merged.
2. Check the parent. A unit may have none: it is then its own delivery, with its own branch, lock and pull request. A parent must be a Feature, Bug or Maintenance, and it must be open. When the M says `Builds on #N` and #N is still open, the run is refused until #N is closed, because the M's code would be missing from the base branch.
3. Lock the branch. The lock is a file in the Git folder that all checkouts share, so it never shows as a change and a run started from another worktree sees it. A branch worked by a live run is refused. A lock left by a run that is gone is taken over only when the developer says yes.
4. Prepare the branch and the worktree, for the M: `<type>/<M>-<slug>`, or for a unit with no M, its own: `<unit type>/<N>-<slug>`. Fugue fetches the branch from origin. When it exists there and the worktree exists, the worktree is reset to it. When the worktree is missing it is created from it. When the branch is not on origin it is created from the base branch. A worktree with uncommitted changes, or a branch with commits origin does not have, is refused, so nothing local is lost. A continued run keeps a local branch that only has commits on top of origin's, and still refuses one that has diverged.
5. The stages. XS goes through: start the analysis (S1), plan, mark ready (S2), start the implementation (S3), implement, check the commits, push, wait for the checks, mark done (S5). S adds start the review (S4) and review after the push. Plan, implementation and review are done by the unit's agents (`UnitAgents`). With no agent set the plan and the review are skipped, and the implementation stops the run, because nothing could change. Because the run asks before each step, it can be stopped at S2 to read the plan. A continued run starts at "start the implementation" (S3): it uses the plan on the ticket, and the implementation agent is given the review findings still open on the pull request. Before any agent runs, a continued run asks each pending decision of the unit's ticket, oldest first, and stops again with the decision printed when no person is present. On an M's shared pull request, a unit gets the open conversations that name it. Older conversations fall back to the files touched by that unit's commits.
   - **Start the analysis.** The unit moves to S1. Its M, when it has one and it is at S2, moves to S3, so a first unit marks the M as in implementation. An M at any other status is left as it is, and a failure to move it is a warning.
   - **Implement.** The agent changes the code and commits it in the worktree. It may make several commits.
   - **Check the commits.** Fugue looks at the commits made since the run began (`base_head`). In a continued run `base_head` is the commit before the unit's first commit on the branch, so the commits of earlier runs are checked too; merges and, on an M's branch, commits tagged for another ticket are left out. With no commit and nothing changed, the unit has failed and the run stops. Each message must follow the commit rules. The implementation agent checks its uncommitted files and commits the work or deletes leftovers. Pending conversation edits hold the run before this check. The history before the run must be intact, or the run stops. Each scheduled commit check sends problems back to the agent and stops the run on its third consecutive failure.
   - **Push.** The branch is pushed (never forced; a rejected push is an error). The M's pull request is opened ready for review, titled after the M, on the first push. Later units are added to its `## Units` list. A standalone unit gets its own pull request, titled `<unit type>[#<N>]: <title>`, with no list. Each push adds a missing link to the M or standalone unit under Development on that ticket. A failure to update the list or link the ticket is a warning.
   - **Review (S).** The reviewer reads the unit's commits, from `base_head` to now. In a continued run this covers earlier runs, and when other commits lie in that range the reviewer is given the patches of the unit's commits only. A blocking finding sends the unit back to the implementation (S3).
   - **Checks.** Fugue waits for the pull request's checks on the pushed commit, the head of the branch (`work.ci_timeout`, `work.ci_interval`). When none appear within `work.ci_grace` seconds the repository is taken to have none, with a warning. A failed check sends the unit back to the implementation.
   - **Done.** When the checks pass the unit moves to S5 and the run ends. The unit stays open, with no Disposition. `fugue work` never merges. See [The delivery flow](#the-delivery-flow).
   - **Going back.** A failed custom command, a blocking review or failed pull request checks all ask "Continue with fixing?" with Yes, No or a note for the agent. No stops the run with everything kept. There is no fixed number of rounds. The question is asked even with `--auto`, because it is a decision.
   - <a name="unit-flow-decision"></a>**Decision.** The implementation agent or the reviewer may end with a `## Needs a decision` block instead of deciding. Fugue records the decision as `Pending` in the Decisions table of the unit's ticket before it is asked, and a failed record stops the run. Then it asks the question, or prints it and stops when no person is present. Only a person at the screen or at a real terminal answers: never `--auto`, a default, piped input or Fugue itself, and the question carries the `DECISION` tag, so unlike "Continue with fixing?" it is not asked or answered with `--auto`: the run prints the decision and stops. The answer is recorded, added under the named M constraint (a constraint is only added to, never renumbered or rewritten), the unit is read again, and the run goes back to the implementation without "Continue with fixing?" in that round. After a review, the open blocking findings go to the implementation together with the answer, and a review that asks for a decision never approves. The commits made before the decision stay on the branch and are not pushed in that round. The unit's status does not change because of a decision. The batch flow does not read the verdict yet.
6. Finish, and let go of the lock.

## The batch flow: fugue run

**Agreed.** `fugue run N` works the units of an open M. Fugue picks up to `work.batch_size` eligible units, including continued units. An eligible unit is open and below S5. Each blocker must be closed, an S5 unit of the same M, or a unit placed earlier in the batch. Fugue orders units after their blockers, using ticket number among units ready at the same time. If units block one another in a cycle, Fugue refuses the run and names the units in the cycle.

1. **Plan.** One plan agent plans all new units of the batch. The input lists dependencies within the batch so each plan can name what it takes from earlier units. Once all sections are valid, Fugue saves the plans and moves those units through S1 to S2.
2. **Build.** Fugue moves the batch to S3. One implementation agent works the units in batch order. Fugue checks the commits for each unit before pushing.
3. **Push and review.** One push opens or updates the M's pull request and lists the batch's units. Fugue moves the batch to S4 for review. An XS-only batch skips review and stays at S3 until the checks finish.
4. **Fix.** Each round asks "Continue with fixing?", including with `--auto`. The developer can give the new implementation agent a note. Review findings send their units back to S3, and failed checks send the whole batch back with the check log. The agent fixes the units in batch order. Fugue checks the commits before pushing again. There is no fixed limit on rounds.
5. **Finish.** After review, Fugue waits for checks on the pushed head. The batch moves to S5 when the checks pass, or with a warning when no checks appear within `work.ci_grace`. Only then does Fugue pick the next batch. The run leaves the pull request open and never merges or closes a ticket.

Refusal, promotion, a third invalid plan answer, a third commit-check failure, or No to "Continue with fixing?" stops the run. Every failure leaves existing commits in place.

When eligible units include work already started, Fugue asks "Continue them?". S2 units are planned again. A live branch lock prevents the run, and taking over a stale lock requires the developer's Yes.

## The delivery flow

**Built.** `fugue merge N` delivers an M with its units or a standalone unit through its own pull request. `fugue work` never merges. Use `--headless` for line-by-line progress, `--quiet` (`-q`) to show only the final line of progress output, and `--project` (`-p`) to override the Project from `GITHUB_PROJECT` or `fugue config`. Every step after the first has a checkpoint except the merge approval step. `--auto` answers those checkpoints.

1. **Decide what to deliver.** Fugue reads the ticket and decides which done check to use. An M delivers its own pull request and its counted units. A standalone unit delivers its own pull request and can have no parent or have an Epic or L parent. Fugue refuses a unit of an M and names the M to deliver. It refuses any other ticket kind.
2. **Lock the branch.** Delivery stops if a live run holds the branch lock. Taking over a lock left by a dead run requires Yes. The default is Yes, and `--auto` leaves the question for the developer.
3. **Find the pull request.** Fugue matches the ticket type and number in the branch name, so a title change does not prevent lookup. It prefers the newest open pull request and otherwise uses the most recently merged one. If the pull request's head branch differs from the current name for the ticket, Fugue also locks that branch. If no matching pull request is open or merged, delivery stops before changing any ticket.
4. **Check that the work is Done.** An M needs at least one counted unit and every counted unit must have Status `S5: Done`. The M's own Status is irrelevant. Open units and units closed as completed count. A unit closed as not planned is left out and stays unchanged. An open unit being dropped still counts until it is closed as not planned. Fugue names every counted unit that is unfinished, with its Status or the reason it could not be read, including absence from the Project. A standalone unit needs only its own `S5: Done` and Fugue reports its Status or why it could not be read if the check fails. Delivery does not read or change its sub-issues. A closed ticket still needs the Done status if it is checked. If no Project is set, Fugue reports that directly.
5. **Check that the tickets can close.** Before any merge or ticket update, Fugue verifies the Project, membership of the tickets it plans to close, and the required Status and Disposition fields and values. It reports missing fields, values or tickets. A pull request already merged on GitHub goes straight to the closing step after the done and closing checks. This path asks no merge question, including with `--auto`.
6. **Check that an open pull request is ready.** It must target the base branch and be open and ready for review. The base is `work.base_branch` when set and the repository's default branch otherwise. If GitHub is still computing whether it can merge, Fugue rereads the pull request a few times and leaves the final determination to the merge attempt. A reported conflict goes to [resolution](#resolving-a-conflict). Otherwise Fugue waits for checks on the head commit using the same time limits as a unit run. Failed checks or a timeout stop delivery before approval. If no checks appear within `work.ci_grace`, the approval question says so.
7. **Resolve a conflict.** See [Resolving a conflict](#resolving-a-conflict) for the built steps and the agreed path back to the readiness check before approval.
8. **Ask for merge approval.** The question shows the pull request, base branch, full head commit SHA, check results, unresolved review conversations, the tickets and their Dispositions, and any units left out. Only the developer can approve by answering Yes. The default is No. `--auto`, stand-ins, agents and GitHub reviews cannot approve. No or unavailable input leaves the pull request open. On Yes, Fugue records the approved SHA and base in a pull request comment. Approval applies to that SHA and that run only.
9. **Merge the approved head.** After Yes, Fugue rechecks Done and stops if the units of an M have changed or the work is no longer Done. It rereads the pull request and stops if it has closed or its head or base has changed. Fugue requests a merge commit with the approved SHA. If GitHub refuses, for example because of branch protection, Fugue reports the reason and closes nothing. If the request fails without a clear outcome, Fugue rereads the pull request. Delivery proceeds only when it can confirm both the merge into the base branch and that the merge commit merged the approved head. If either confirmation fails, the run stops and closes nothing.
10. **Close the delivered tickets.** Fugue rechecks Done before making any closing updates. If a counted unit is no longer Done or the set of counted units has changed, the run stops and closes nothing. A standalone unit must still pass its own done check. Fugue also requires confirmation that the pull request merged into the base branch before it sets any Disposition or closes any ticket. It processes an M's counted units first with `Developed` and the M last with `Merged`. A standalone unit gets `Merged`.

GitHub can close the linked M or standalone unit at merge, before delivery sets its fields. For an open ticket, Fugue sets Disposition, sets `S5: Done`, then closes it as completed. For an already closed ticket with no Disposition, it sets `S5: Done` first and Disposition last so the Disposition marks a completed update. It keeps an existing Disposition on a closed ticket and leaves a standalone unit closed as not planned as it is. Delivery leaves Epic and L parents, branches and worktrees in place.

If closing fails partway through, Fugue reports where it stopped, what it closed and what remains. Updates that took effect are kept. A new run reads GitHub's current state and completes the remaining steps. It asks for a fresh approval if a merge is still needed and reports when the tickets are already delivered. If two runs on different machines race to merge, only one merge succeeds. The other run stops if it cannot confirm the approved merge, and closing can be repeated safely.

### Resolving a conflict

**Built.** When the pull request conflicts with the base, Fugue starts a merge of the base into the delivery branch in its worktree (C1). It gives the resolver the conflicted files and, for each side, commit messages and diffs for those files. Ticket text is supplied only as extracts when the resolver requests it (C4).

**Agreed.** The full path below follows [#388](https://github.com/Folt-CLI/fugue/issues/388). Resolution always precedes the approval question (C2). After a push without force, Fugue rechecks whether the pull request conflicts and waits for checks on the head before asking. Approval binds to that exact head SHA. See the [step checkpoint](#before-every-step-the-checkpoint) and [unit-flow decision handling](#unit-flow-decision).

```mermaid
flowchart TD
    A{Does the pull request conflict?} -- Yes, within the limit --> B[Merge the base in the worktree and gather both sides' history]
    A -- Yes, limit reached --> S[Stop without pushing]
    A -- No --> C[Wait for checks on the head]
    C -- Ready --> D[Ask for approval of that head]
    C -- Failed or timed out --> S
    B --> R[Resolver edits and runs checks]
    R -- First context request --> T[Fetch named ticket extracts once]
    T --> R
    R -- Decision or second context request --> L[Look up the decision if eligible]
    L -- Verified answer --> K[Keep the answer and its source]
    L -- No answer or repeated decision --> U[Ask the developer]
    U -- Answered --> K
    U -- No input --> S
    K --> R
    R -- Resolved --> M[Fugue commits the merge with its settlement record]
    M --> V[Review the resolution]
    V -- Decision --> L
    V -- Blocking finding, rounds left --> R
    V -- Blocking finding, limit reached --> S
    V -- No blocking finding --> P[Fugue pushes without force]
    P --> A
```

| Final block | Role | What Fugue does |
| --- | --- | --- |
| `## Resolved` | Resolver | **Built.** Accepts the outcome. **Agreed.** Commits the checked resolution and sends it to review. |
| `## Needs context` | Resolver | **Built.** Reads the named tickets on the first request and sends the extracts to the resolver. Converts a second request into a decision. |
| `## Needs a decision` | Resolver or reviewer (resolution) | **Built.** Parses the resolver's decision. **Agreed.** Routes it through the parent-ticket lookup before asking the developer, subject to the lookup limit. |
| `## Found in a parent` | Lookup agent | **Agreed.** Checks that the exact quote appears in the named parent ticket's text and that the ticket is one Fugue read. Gives the resolver a verified answer and its source (C9). |
| `## Not found` | Lookup agent | **Agreed.** Asks the developer using the [unit-flow decision handling](#unit-flow-decision). |

**Built.** A resolver result with no allowed block or more than one is a failure. A context request must name at least one ticket.

**Agreed.** For lookup, Fugue reads the delivery's parents nearest first. For a unit of an M, it reads the M and the tickets it builds on. For an M, it reads the tickets it builds on and its Epic or L grouping parent. For a standalone unit, it reads its grouping parent if present. It reads the Summary, numbered constraints and Solution, skips comments, and skips closed or unreadable parents (C8).

**Agreed.** A lookup response with neither block counts as not found. When there are no parent texts to look up, the decision goes to the developer. The reviewer gets the merge diff, the settlement record and the ticket answers with their quotes. A quote that fails to settle the decision is a blocking finding.

| Limit | Per | What happens at the limit |
| --- | --- | --- |
| One context fetch (C5, C6) | Resolution | **Built.** Fugue sends only the Summary and numbered constraints of each named ticket. A second request becomes a decision. |
| One lookup (C10) | Decision | **Agreed.** A repeated decision goes straight to the developer. |
| Two fix rounds (C13) | Run | **Agreed.** A blocking finding sends the resolution back to the resolver while rounds remain. After two rounds, another blocking finding stops the run without a push. |
| Two resolutions (C13) | Run | **Agreed.** If a third resolution is needed, the run stops and leaves the remote untouched at that point. |

**Agreed.** The settlement record is part of the merge commit message. It has one entry per conflicted file describing how it was settled. Each ticket answer includes the ticket number, exact quote and the choice it settles. The record identifies developer answers and any parents skipped in lookup. C11 fixes what the record contains. The exact entry layout belongs to [#427](https://github.com/Folt-CLI/fugue/issues/427).

**Agreed.** The approval question reads the conflicted files, how they were settled and the ticket answers from the commit's record, independently of run memory (C12).

**Agreed.** Delivery handles these cases.

- If the base moves after a push and the pull request conflicts again, Fugue starts a new resolution before approval, subject to the two-resolution limit. Lookups start fresh.
- If a run stops after the merge commit and before the push, the next `fugue merge` resumes at review when that commit's second parent is the base tip. The commit already records the ticket answers.
- If the resolver raises the same decision again after a ticket answer, Fugue asks the developer. The same applies if the reviewer rejected the ticket answer.
- If input is unavailable and the parent tickets supply no answer, Fugue stops with the pull request unchanged. If a parent ticket supplies a verified answer, the run continues without input.
- If the quote is absent from the named ticket or Fugue did not read that ticket as a parent, the find counts as not found (C9).

## Before every step: the checkpoint

**Built.** Before each step except the first, the run normally asks "Continue with X?" (yes by default). The question is tagged as a permission. The Question flow skips these checkpoints.

- A **no** stops the run. The run is Stopped and not Finished. The same question is held back quietly, and the developer brings it up with `r` and can say no again as often as they like. A yes goes on. The status bar says "Stopped" and "press r to continue".
- `--auto` answers permission questions by itself with their default, says so ("yes (automatic)") and records it as automatic. Other questions are still asked.
- A terminal prompt cannot hold a question for later, so with `--headless` a no ends the process and leaves the run Stopped. Another invocation starts a new run and checks the worktree again.

See [the interface](interface.md#run-states).

## Opening a conversation from a flow

**Built.** From a flow step, call `await ctx.deps.converse("Discuss the trade-offs before drafting the proposed changes.")`. `FlowDeps.converse(purpose)` requires an active run. Core opens or reuses that run's conversation agent, reports `ConversationOpened` with the purpose and gives the agent the first turn. The step awaits the developer ending the thread with `/end` or its screen shortcut. A general flow-opened conversation offers the ready tool. The Question uses its own end check and toolkit.

The screen sends replies and answers directly to the thread. In line-by-line mode the reporter converts each reply or question into a free-text prompt in turn. End of input or no terminal input stops the flow as an unanswered question. Existing M and unit flow questions keep their content, choices and defaults.

The run waits for a conversation in three cases. A developer has held a work agent, pending conversation file changes hold the run between steps, or the flow itself has opened a conversation. A developer-opened read-only conversation can run alongside the flow. A request to edit files from a flow-opened conversation inside a running step is refused because the step is waiting for the conversation to end.

## The Question flow

**Built.** `fugue work N` opens one Talk conversation for the whole Question run. An Incident remains unsupported by `fugue work`.

```mermaid
flowchart TD
    A[Require the screen and lock the Question] --> B[Read saved material]
    B --> C[Open Talk and give the agent the first turn]
    C --> D[Discuss the idea]
    D --> E[Preview a proposed write or experiment]
    E --> D
    D --> F[Developer requests an end]
    F --> G{Unsaved talk?}
    G -- yes --> H{Save first?}
    H -- keep talking or save fails --> D
    H -- save succeeds or end without saving --> I{Experiments unfinished?}
    G -- no --> I
    I -- yes --> J{Cancel and end?}
    J -- keep talking --> D
    J -- cancel --> K[Finish and release the lock]
    I -- no --> K
```

### Start, confirm and end

1. Refuse before any change if effective settings enable `--auto`, `--headless` or `--quiet`, or the full screen is unavailable. Name the reason. Refuse a live ticket lock. Require an explicit Yes, with No as the default, to take over a stale ticket lock or to reopen a closed Question. Reread the Question under the local ticket lock before opening Talk.
2. The agent speaks first. On a new Question it describes what it understood and asks about the first open point. A later run starts a fresh conversation from the ticket, its recorded answers, the current idea file and decisions, experiment reports and M tickets. The opening reply explains where the idea stands, progress on the M tickets and what is open. The developer can revisit any decision while talking. There is no turn or question limit.
3. Preview each hosting service write and apply it only when the developer selects its confirming option. A typed reply, including `yes`, is a note to discuss before showing a revised preview. Interrupting or withdrawing a confirmation skips the write. Status moves, recorded tool answers about the idea and reports of accepted experiments have no separate confirmation.
4. Only the developer requests a normal end, with `/end` or Ctrl+G. Fugue interrupts an active reply and, if the developer spoke or answered since the last save, offers **Save first**, **End without saving** and **Keep talking** while the session is open. Save first uses the normal idea preview. A successful save proceeds to the experiment check. A declined or failed save keeps Talk open.
5. If experiments are running or queued, offer **Cancel experiments and end** or **Keep talking**. On normal exit, remove experiment folders and release the lock. Fugue leaves the Question open. A killed process or closed screen skips the end checks. A conversation agent error stops the run. The next run starts from what was saved and clears abandoned experiment folders. Fugue writes an ownership marker into the folder it creates and deletes only a folder that holds that marker. A folder with the expected name and no marker is left in place and stops the run with its path.

With a Project configured, the run moves To Do to In Analysis and advances to Ready for Implementation when the first M is created. On normal exit it restores To Do if this run moved the Question to In Analysis, neither an idea file nor an M was added and the Status is still In Analysis.

### Save the idea

The developer can request a save at any time. The agent proposes one when an idea or a change of mind settles. Confirming attaches the next `idea_<n>.md` and leaves Talk open. The highest numbered idea file is current. Earlier files stay intact and their numbers are never reused. Each file records the idea, what changed and why, decisions in force, decisions replaced or dropped, what was learned and what is open. A decision keeps its ID and wording. Changing it assigns a new ID.

Analysis lists the idea files and what changed. Solution holds the decisions in force and the M ticket table. Summary and Scope stay as written. Details records answered tool questions about the idea and omits confirmations. If a newer idea file appeared, return it so the agent can draft again. If the ticket section covered by a preview changed, refresh the preview and ask again.

### Create and revisit M tickets

When a piece is solid, compare it with existing M tickets and save the decisions it relies on before drafting. Preview the title, type, full body, decision IDs, Builds on references and blockers. Create opens a Feature, Bug or Maintenance as a native sub-issue of the Question, with Size M, Status To Do, the Question's milestone and assignees, and no Component. The M cites saved decision IDs under `Agreed in #<Question>`. Builds on references other work. Drop ends the proposal until the idea changes. If creation partially succeeds, report what exists and require a fresh confirmation to complete it without duplicating the ticket.

After a saved change of mind, list every M that cites a replaced or dropped ID, plus any the agent names with a reason. Preview actions one at a time and reread the M before applying the action. A change in state or in the previewed section calls for a new proposal.

| M ticket state | Proposed action |
| --- | --- |
| Open, To Do, with no units | Rewrite after showing the old and new versions, or close as not planned if the piece was dropped. A rewrite resets Analysis and Solution and keeps Details. |
| Open, with work started or units present, before Done | Warn, then offer a note, a follow-up M that builds on this M, or Leave as is. |
| Done or closed as completed | Offer a new M that builds on this M, or Leave as is. |
| Closed as not planned | List for reference. |

A follow-up preview says that its units wait until the M it builds on is closed. Leave as is records the choice on the Question. After an interruption, the next run raises open M tickets still citing retired decisions with no recorded choice to leave them as is.

The agent can also preview a dated entry under Notes in another ticket's Details. It records the idea, a surface judgement of how it might help or hurt, and the source Question number. Closed tickets and Epics are refused.

### Run experiments

Each proposal shows what to try, why, the turn limit and the spend threshold, which the last model call can cross. It names the environment files, private keys and credential files it would leave out of the committed files and says the report will be attached. Only choosing **Run** or submitting the **Add to the experiment and run** field accepts the proposal. A message sent from the Talk composer returns to the agent as a note and starts nothing. The agent discusses the note and shows the preview again if the experiment is still wanted. Each acceptance gets its own number. Experiments run one at a time in the background in separate temporary folders, and Talk stays open. The [experiment agent's sandbox](agents.md#experiment-agent) enforces the execution boundaries.

Ctrl+B in Talk shows running and queued experiments and lets the developer cancel one. On completion, failure, a limit or cancellation through the screen, Fugue attaches `experiment_<n>.md` with the outcome and findings, then supplies the report to the conversation agent. If attaching fails, Fugue reports the error and still supplies the report to the agent. The report waits for the reply to finish and stays queued while a tool question is pending.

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
    E --> V{Versions attached, none accepted?}
    V -- no --> F[Analysis agent writes versions, may ask]
    V -- yes --> W{Choose among them?}
    W -- analyse again --> F
    W -- choose --> H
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

1. Read the ticket and its project fields. Refuse a ticket that is not a Feature, Bug or Maintenance, is not at S0, is blocked, or already has units. Read the tickets it names under `Builds on`: one that cannot be read stops the run and is named. If the M's native parent is a Question, give the analysis agent the Question body and current idea file, when present, alongside the M body and the Builds on bodies.
2. Move the M to S1.
3. **Write the versions.** When `logic_<n>.md` files are already attached and no version was accepted (the Solution does not start with `**Selected:**`), the run first asks whether to choose among them or to analyse again. Choosing is the default and goes straight to step 4 with the attached files and the recommendation in the Analysis, without running the analysis agent. The question is a decision, so `--auto` does not answer it. Otherwise the analysis agent reads the M, the tickets it builds on and the code, and writes two to four complete versions of the logic. Each is attached to the M as `logic_<n>.md`, numbered after the files already there and never reusing a number. The Analysis section holds the decision and a comparison table that links each file. The Solution is untouched. The agent has no tool to search tickets.
4. **Choose a version.** The developer picks a file (the recommended one is preselected), gives another idea, gives a note on a version, or stops. An idea or a note is written by the agent as a new numbered file and the Analysis is written again; an earlier file is never overwritten. A picked version is shown and accepted or not. There is no limit on the rounds, and `--auto` never answers these questions. Stopping keeps the files and puts the M back to S0.
5. **Write the Solution.** The accepted version's flow, rules, edge and failure cases and constraints are copied into the Solution, with the constraints as one numbered list. The files stay attached as the record of what was offered. The unit flow reads the logic from the Solution and never from a file.
6. **Propose the units.** The Delegator splits the Solution into units: a type, a size (XS or S), one aspect, the constraints each carries by number, what it depends on and a Component, and a ticket body in the unit template. The answer is checked before it is shown: its template, the constraints it cites and the order of its dependencies.
7. **Create the units.** The developer confirms the list. The question is a permission, so `--auto` approves it and says so. On yes each unit is created in order as a sub-issue of the M, with its type, the M's milestone and assignees, its blockers, its Size, its Component and Status To Do. A Units table with their numbers is added to the Solution. A failure half way stops the run and names the units that exist; nothing is retried and the developer finishes by hand. On no, the run stops with the Solution on the ticket and the M back at S0.
8. Move the M to S2.

**The feedback loop.** The analysis agent has the question tools. It asks one question at a time, only about a point that changes the logic and that the ticket cannot settle, with its reason and its own suggestion. There is no limit on the questions, and they are asked also with `--auto`. Each question and answer is added to the Questions and answers table in the M's Details. The Delegator has no question tool and asks nothing.

**Open.** What happens to an M left in S1 when the process is killed and not stopped by a question. Files from an earlier run stay attached: a later run offers them, and continues their numbering when it analyses again.

## Changing a unit's steps

**Built.** The conversation agent reads the schedule with `read_unit_steps` and proposes the full replacement with `propose_unit_steps`. `UnitStepChanges` validates it through `UnitStepList`, previews the before and after lists, shows the entire text of any custom command and names the checks, status updates or pushes being removed. The developer must explicitly confirm, including with `--auto`.

- Core refuses changes to started positions, including the step currently running. The first four steps stay in order. Implementation and commit checking are required, and “Fix what failed” stays last as the conditional repair step.
- Core refuses unknown steps and any list missing a prerequisite in order. Planning can be removed only if a plan already exists on the ticket. Commit checking follows the last implementation. Review and CI checks need an earlier push. Removing the remaining pushes also requires removing pending reviews and CI checks.
- Existing stages can be repeated when their prerequisites are met. The outline numbers repeated display names such as “Check the commits 2”.
- A custom agent step has a title, an instruction and read-only or write access. It runs after worktree preparation and, if it can write, after implementation. It appears in AI as a work agent and can be steered. Its answer is displayed, and an agent error fails the step.
- A custom command step has a name and a command. It runs after worktree preparation and implementation, with the time limit set by `work.command_timeout`. Failure, including an unavailable command or a timeout, uses the existing “Continue with fixing?” question. If the developer continues, the repair returns to implementation and the step runs again.
- Core revalidates the whole list after confirmation. A proposal that would change a step that started in the meantime is refused without applying any part. An identical proposal reports that there is nothing to change. On success `UnitStepsChanged` updates the checklist and local record with the current run's schedule. If the next step changes at a pause, core withdraws the stale question and asks again with the new step and the same choices and default. The schedule is scoped to the run.

### Verification before a push

Implementation, write-access custom agent steps, custom commands and commits from the conversation agent make verification due. Core adds any missing commit check before the next push. When delivery remains enabled, core adds a push if a pending review or CI wait would otherwise use an older head, or if the change follows the final push. A repair respects confirmed removal of delivery. Added verification is shown in the checklist and recorded with the revised schedule.

## Previews, selections and what needs the developer

| Moment | Control | Automatic with `--auto`? |
| --- | --- | --- |
| Continue with the next step | yes or no | yes (a permission) |
| Reopen a Question or take over a stale ticket lock | Yes or No, default No | unavailable for Questions |
| Save an idea, create or revisit an M, or add a note during a Question | preview and explicit confirmation | unavailable for Questions |
| Run a Question experiment | Run, Add to the experiment and run, or No | unavailable for Questions |
| Pick an M's version | ask, with Other | no (a decision) |
| Approve a merge | Yes or No, default No | no (a decision) |
| Approve an analysis preview | yes or no, with the preview as the body | **Open** |
| Confirm the list of tickets to create | form or table | **Open** |
| Missing Size | pick | no |
| Review follow-ups to file | yes or no | yes, to be tagged a permission |
| Apply a Talk step change, including a custom command | before and after lists and explicit confirmation | no |
| Send a Talk pull request reply, resolution or review | action preview and explicit confirmation, default No | no |

## Run records

**Built.** Every event of a run is stamped with the run id and the flow, and appended to `.fugue/runs/<run id>.jsonl` in the repository when recording is enabled. The record includes questions and answers, Talk messages and replies, interruptions, tool actions with their input and results, worktree changes and revised step lists. Automatic run answers are marked. The folder can be moved with `work.runs_dir` and recording turned off with `work.record_runs`. Conversations stay local and a new invocation starts with fresh threads and the default schedule.

**Open.** The `fugue work` record does not restore a stopped run from its last step.
