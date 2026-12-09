# Review and follow-ups

## The two kinds of finding

**Agreed.** The developer switched to blocking and non-blocking: "we have 2 discoveries, BLOCKING, NON_BLOCKING. Blocking means an issue that is very obvious and breaking, non-blocking means that its a very thin edge case and it can be handled at a later date, this doesn't mean we forget it, it has to be made into a ticket." There is no limit on review rounds: "Review doesn't have strict limits".

**Blocking.** A defect in code the unit touched blocks if it causes a wrong result that matters in ordinary use or breaks an item of the ticket's expected behavior example. An odd setting, rare timing or an unlikely chain of events keeps a defect from blocking even when the plan lists the case. A defect that can lose data, open a security hole, or merge or close the wrong thing blocks however unlikely it is. After the first review, only defects introduced by the fix that meet this rule and defects with those severe consequences can block as new findings. The reviewer gives the steps and inputs that trigger each defect. At most three per round, ranked. Blocking findings go back to the implementer, who runs the project's checks before committing the fix. Fugue checks the commits and pushes before the next review.

**Non-blocking.** A thin issue that can wait, possibly for a later release. At most five per round. They never stop a unit, and they are never forgotten.

## Who reviews what

- An XS on its own or in an XS-only batch skips review. In a batch under review, the XS units' commits are context. Findings on them are non-blocking unless they can lose data, open a security hole, or merge or close the wrong thing.
- The reviewer reads the unit's commits with the ticket, the M ticket's Solution when available, the plan and the diff. It leaves out anything another unit guarantees under the M's constraints. The review input marks a later review when the run has already reviewed the unit or an open blocking conversation belongs to it. It reads the code with read-only commands and posts its blocking findings on the pull request through Fugue's tools. The checks have not run yet when it reviews, so it leaves them out; a failed check goes back to the implementation with its log.
- It reports only what the project's checks would not catch.
- It verifies each finding before reporting it. For a confirmed defect, it names the inputs and quotes the line. A real mechanism with an uncertain trigger is plausible and non-blocking unless it can lose data, open a security hole, or merge or close the wrong thing. It drops refuted findings.
- It does not repeat a finding that was rejected, unless it can show the reason does not hold.
- A change that no scenario needs, in files the plan did not name, is reported as scope creep. It blocks only under the blocking rule.
- One finding names every place with the same cause as `path:line`. A blocking finding is anchored on a changed line, and a non-blocking finding is a single bullet on one line.
- A finding about something outside the unit's diff is not part of the review. It is reported separately, so it can become an Incident.

## A finding names its unit

**Built.** Blocking conversations start with `**Blocking** (#<unit>):` and every non-blocking bullet carries `(#<unit>)`. For a single-unit run, Fugue fills in the number.

- When a finding names no unit or names a unit outside the batch, Fugue uses the batch commit that last changed the anchored line. If no batch commit changed that line, it uses the batch unit that last changed the file. If no batch unit touched the file, the finding is outside the change.
- When a finding names several units, Fugue uses the latest named unit in batch order.
- Older conversations without a unit fall back to the files touched by each unit's commits. If several units touched the file, the finding goes to the latest of them in batch order.

Each fix round starts a new implementation agent, which fixes findings unit by unit in batch order. There is no fixed limit on rounds.

## Two kinds of non-blocking finding

The developer: "i expect non-blocking issues to be something simple and not logic binding, example: a typo or something in a string. I've seen this happen. I want these caught of course, I'm just not sure where to file them. IF ITS A LOGIC GAP, then that does need its own separate ticket with M size I agree."

The reviewer labels each non-blocking finding as one of two kinds. When in doubt, it is a gap.

| Kind | What it is | What the reviewer gives | Where it goes |
| --- | --- | --- | --- |
| Nit | The fix changes no behaviour and needs no decision: a typo in a string, a wrong word in a document, a misnamed variable. | The exact change: file and line, current text, new text. | An XS ticket in the backlog |
| Gap | The fix means choosing how something should behave: an edge case the logic does not cover. | The gap: which case, what happens now, what should happen, and one or two example fixes. | A Bug ticket (size M) in the backlog |

## Where they are filed

**Agreed.** The developer decided: "Have them in the backlog, and when relevant M tickets get created they can be moved." The reason follows from a rule of the process: a parent waits for its closed children. A non-blocking finding may be handled much later, possibly in a later release, so it can never be a child of the M it came from, of that M's L, or of a release Epic. Any of those would hold the release open.

- **Milestone:** `Backlog`, which the process already uses for work that is not scheduled in a release.
- **Parent:** none. They stay loose until a relevant M exists, and then they are moved under it.
- **Priority:** low. **Status:** `S0: To Do`.
- **Origin:** the body says where it was found, as a plain reference: the unit ticket, the commit, the file and line. This traces the origin and blocks nothing.
- **Nits:** an XS ticket whose type follows the file: Documentation for documents, Test for tests, Task for anything else. They are filed one per review round per file type, with every exact fix listed. The developer has not objected to this grouping and has not confirmed it. **Open.**
- **Gaps:** a Bug ticket, which is an M, with the logic gap and example fixes in the Bug template. Each is picked up later like any M, by building its logic.
- **Dedupe:** the backlog is searched first. An existing ticket for the same thing is linked and nothing new is created.
- **Outside the diff:** a finding about code the unit did not touch becomes an Incident, as the process documents say. A tiny nit in untouched code is not reported at all.

An XS in the backlog without an M parent is worked on its own: it is its own delivery, with its own branch and pull request. It can still be attached to an M first when one covers it.

## When and by whom

**Agreed.** Fugue files them and never the reviewer, right after a review round. Filing is tagged as a permission, so an automatic run files without stopping, and an interactive run shows the list first with yes preselected.

The record: one short comment on the unit's ticket listing what was deferred ("Deferred to #31, #32"), and a follow-ups line in the M's pull request description.

**Agreed, changed from the first design.** Blocking findings are posted on the pull request as a review with a comment on each line, by the reviewer app `fugue-reviewer`, so they can be answered and resolved. Non-blocking findings are posted only at the end: when a review has blocking findings, the non-blocking ones go to the implementation with them and are fixed, and nothing is ticketed for them; only when a review has nothing blocking are the non-blocking findings filed as tickets, with a plain comment on the pull request that points to each ticket (not a code review). **Built:** the blocking side and the exchange between the two agents. **Open:** the filing, which needs tickets created with a type and a milestone.

## The two agents talk on the pull request

**Built.** The pull request's conversations are the chat. Before changing code, the implementation checks whether each finding can happen and qualifies as blocking. For a valid blocking finding it fixes every place with the same cause. For a finding that fails either check it replies with the reason and changes no code for that finding. On the next round the reviewer reads each open finding against the new code and resolves the ones that are fixed. It judges each dispute. If the reason holds, it agrees and resolves the conversation. Otherwise it answers and leaves the conversation open. The reviewer's replies come from the reviewer app and the implementation's from the account of the token, so the two sides can be told apart. Resolving uses the account of the token, because GitHub refuses it to the app with its present permissions.

## Later: triage

When a relevant M is created, backlog tickets can be attached to it. A `fugue triage` command could do it. It is not planned for now.

## What needs building

- A GitHub action to create an issue with a type, a milestone and the Priority field.
- A GitHub action to attach an issue under a parent (native sub-issues) and to add a blocked-by link. githubkit has both.
- A search of open tickets for duplicates.
- The reviewer's typed output: kind, file, line, what goes wrong, reproduction for blocking, exact change or example fixes for non-blocking.
