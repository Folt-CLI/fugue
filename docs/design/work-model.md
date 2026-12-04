# The work model

This document defines the tiers of work, what each tier is for, which issue types belong to it, what it produces, and how information passes from one tier to the next. It is the model the developer arrived at after trying two earlier ones. See [the decision log](status-and-open-points.md#the-decision-log) for how it changed.

## The four tiers

| Size | Types | Kind of work | Agent | Produces | Code |
| --- | --- | --- | --- | --- | --- |
| XL | Epic | groups a release | none | nothing | no |
| L | Question, Incident | exploration | interview | decisions, and M tickets | no |
| M | Feature, Bug, Maintenance | logic | logic (analysis), delegator | the logic versions, the Solution, and S and XS tickets | no |
| S | Task, Test, Documentation | a unit of work, reviewed | plan, implementation, reviewer | commits on the M's branch | yes |
| XS | Task, Test, Documentation | a unit of work, not reviewed | plan, implementation | commits on the M's branch | yes |

**Agreed.** The mapping of types to tiers is the developer's: "XL -> Epic, L -> Question/Incident, M -> Feature/Bug/Maintenance, S/XS -> Task/Test/Documentation". All nine issue types of the project are used. The type decides the tier. Size only separates XS from S. A ticket whose type and size disagree (a Feature of size S, say) stops the run with a clear message.

Only S and XS tickets produce code. L and M tickets produce documents and tickets.

## L: the interview

An L ticket is exploratory. The developer's example: a new feature that might require libraries, or the foundation for something huge, is an L.

- **Agreed.** An interview agent explores the idea with the developer, using the question tools (see [Agents](agents.md#tools-for-asking-the-developer)).
- **Agreed.** It returns the record of the interview, the decisions, and a proposal of M tickets.
- **Agreed.** The proposal of M tickets is shown to the developer for confirmation and is not uploaded to the ticket. The developer's words: "the list of M tickets is not uploaded to the ticket".
- **Agreed.** An L creates M tickets only, never S or XS tickets. The developer's words: "No L can NOT create S and XS directly."
- **Agreed.** An Incident at L is explored the same way, with its own ticket template. Its M tickets are Bug or Maintenance tickets. A Bug explains the logic gap and gives example fixes.
- **Agreed.** The decisions are written as constraints with ids (C1, C2, and so on) so that later work cites an id and never copies the text.

## M: the logic

An M ticket builds the logic of one feature, one bug fix or one piece of maintenance. The developer's words: "Logic Question (Details Logic about how a feature/bug should work/get resolved)". Everything an L chooses is built on by an M, in terms of logic.

- **Agreed.** An M does not need an L above it. The developer's words: "logic feature can be developed on top of previous L level work".
- **Agreed.** When an M reuses logic that was built earlier, the logic agent names that ticket (`Builds on #N`). It does this only when that logic exists. This is a reference and never a copy.
- **Agreed.** The analysis agent writes a few complete versions, each attached to the ticket as `logic_<n>.md`. The developer reads them and picks one, gives another idea or a note (which becomes a new file), and accepts one. The recommended version is preselected. The accepted version is copied into the Solution.
- **Agreed.** Flows and diagrams are key. The developer: "flows and diagrams will be KEY on this agent". Every version carries its own diagrams, and the Solution of the ticket holds the accepted flow, rules, edge cases and numbered constraints.
- **Agreed.** `fugue work M` creates the S and XS tickets. It writes no code. The developer's words: "i want fugue work M to create the tickets, the actual work will be done with fugue work S/XS".
- **Agreed.** An M is a bug explanation when it is a Bug: it explains the logic gap and gives example fixes.
- **Open.** The sketch the developer gave for the logic document is: Context ("We don't have a feature in relation to a friends list"), Scenarios, Examples, with a messaging app as the example. The current logic template has flows, states, rules and edge cases but not Context, Scenarios and Examples as sections. See [open points](status-and-open-points.md#open-points).

## S and XS: units of work

Units are small pieces of an M's logic, turned into code.

- **Agreed.** An S or XS may have an M parent, and may stand alone. A small change to something that already exists, such as adding an option to a command, needs no M to be designed around it. A unit with an M above it is a commit on the M's branch and carries `Agreed in #<M>`. A unit with no M is its own delivery: its own branch named by its own type (`task/<N>-slug`, `test/<N>-slug`, `documentation/<N>-slug`), its own ready pull request titled `<unit type>[#<N>]: <title>` with no `## Units` list, and its own commit tag. The ticket is then the whole contract and has no `Agreed in #<M>` section. It is created by the developer, or by `fugue new`, with no Delegator. The rule mirrors an M standing without an L when an L that covers the functionality already exists.
- **Agreed.** They are always automatic. There are no triggers and no questions, because the logic comes from the M. The developer: "There will be no triggers under S/XS they will ALWAYS be automatic BECAUSE the logic comes from the M tickets".
- **Agreed.** The plan agent reads the logic and plans the unit concisely: which files, and how. It does not explore.
- **Agreed.** The implementation agent reads the plan and the ticket and writes the code.
- **Agreed.** An S is also reviewed. An XS is not.
- **Agreed.** The unit's work is commits on the M's branch. There is no branch or pull request per unit. See [Branches, commits and pull requests](branches-and-commits.md).

## The pipelines

```mermaid
flowchart LR
    subgraph L["L: Question or Incident"]
        direction LR
        L1[Interview] --> L2[Decisions] --> L3[Confirm M tickets] --> L4[Create M tickets]
    end
    subgraph M["M: Feature, Bug, Maintenance"]
        direction LR
        M1[Logic versions] --> M2[Developer picks] --> M3[Full logic] --> M4[Preview and approve] --> M5[Create S and XS tickets]
    end
    subgraph S["S: Task, Test, Documentation"]
        direction LR
        S1[Plan] --> S2[Implement] --> S3[Gate] --> S4[Review] --> S5[Commit and push]
    end
    subgraph XS["XS: Task, Test, Documentation"]
        direction LR
        X1[Plan] --> X2[Implement] --> X3[Gate] --> X4[Commit and push]
    end
```

- **Agreed.** S: plan, implement, review. XS: plan, implement. The developer: "S gets -> analysis -> implementation -> review, xs gets -> analysis -> implementation". The gate runs before the commit in both, as in the earlier design.
- **Built.** The pipelines in `core/work/nodes.py` are still the older table (XS: implement, gate. S: analyse, implement, gate. M: analyse, implement, gate, review) and route by the old types. They are to be replaced. See [status](status-and-open-points.md).

## Promotion

Only the agent that analyses a ticket may say it is bigger than it was sized, or that it is another type. It must give the evidence.

- **Agreed.** The plan agent may promote an XS to an S, and an S to an M. An S that finds a design question the logic does not answer, or logic that is missing, becomes an M, because someone has to decide the behaviour first. The developer: "Yes thats right XS can be promoted to S as well now".
- **Agreed.** A promotion changes the type with it, since the type decides the tier. The agent names the new type.
- **Agreed.** An S promoted to M drops its own implementation and becomes a logic ticket. It goes through the preview approval first.
- **Agreed earlier, to confirm now.** An M could become an L when its decision is architectural. The first design said "M can become an L if the architecture changes". The new model makes M a logic ticket, so whether the logic agent can still promote to L is **Open**.
- **Superseded.** "XS never changes because it doesn't have an analysis agent, and that's on purpose." XS now has a plan agent, so this no longer holds.
- **Agreed.** Nobody lowers a size because a change looks small. A short change in a risky area is not small.

## Triggers

The first design had four triggers that made the analysis stop and ask the developer: requirements materially ambiguous, alternatives with meaningfully different user-visible behaviour, a significant architectural commitment, a destructive or hard-to-reverse change. When none fired, the policy selected the recommendation.

**Agreed.** In the new model the triggers are gone as a mechanism. At M the developer always picks, with the recommended version preselected. S and XS never ask. Escalation remains in the form of promotion.

## How information passes down

The developer's words: "YES INFORMATION MUST BE PASSED DOWN. BUT WE NEED TO BE CAREFUL NOT TO REPEAT INFORMATION WASTEFULLY".

Each tier has two parts: **the ticket**, which is the overview for the developer, and **a file**, which holds the specifics for the next agent. Each fact lives in exactly one of them.

| Tier | The ticket (overview) | The file (specifics) |
| --- | --- | --- |
| L | the decision, the constraints with ids, consequences, the M tickets created | the conversation record (attached) |
| M | the decision, the comparison of the versions, the accepted logic with its numbered constraints, the units created | the versions, attached as `logic_<n>.md` |
| S, XS | the unit as the implementation unit specification lays it out: summary, target, changes, verification, `Agreed in #M: C2` | the plan, saved as an artifact on the unit's ticket |

Rules:

- **Agreed.** A ticket cites constraints by id (`Agreed in #5: C2, C4`) and never copies their text.
- **Agreed.** The job builder expands the cited ids into the agent's prompt at run time, from the one place they are written. Nothing is copied between documents.
- **Agreed.** The plan agent reads the M's logic and the L's constraints that the M cites. The implementation agent reads the ticket and the plan.
- **Agreed.** The ticket carries no file paths, symbols or line numbers. A fact about the code goes in the file, with `path:line`, marked verified or unverified. A Question has no file of its own, so its facts stay in its analysis for the children to read.
- **Agreed.** There is no list of allowed files. The developer: "Anthropic's Allowed files, i rly dont like that, that is extra tokens for no reason. What if the implementation needs extra things the analysis didn't account for, then the run is blocked. Screw that." The plan says where the change is expected, and says so in the template: it is not a limit.

## What the plan carries

**Agreed.** The unit's file is `plan.md`, and it carries what to change and where. The developer first objected to putting this in the analysis: "if we say what to change, where to change, what to verify, how to verify, that's A LOT OF TOKENS for nothing". They then changed their mind: "We have plan.md which will carry what to change and where". So the split is:

- **The logic** (the M's file) says what the feature or fix does, as flows, rules and cases. It names no files.
- **The plan** (the unit's file) says where the change is expected and how, and it is the plan agent's job. It stays concise, and it reads the logic and does not explore.

## Grouping

**Agreed: not part of `work`.** The developer first said "Unblocked XS/S tickets run through the same Analysis agent since it relies on the M ticket". They then decided it is not for now: it will be a different command, and `fugue work` targets one ticket only.

- Grouping means planning all the unblocked units of one M in a single plan-agent run, so the logic is read once. A unit that is blocked by another would wait, because its plan can depend on code the blocker adds.
- Until that command exists, each unit is planned by its own `fugue work`.

## Statuses

The agreed status values are `S0: To Do`, `S1: In Analysis`, `S2: Ready for Implementation`, `S3: In Implementation`, `S4: In Review` and `S5: Done`. S3 and S4 go both ways: a blocking review finding sends a unit back to S3.

- **Open.** The project on GitHub still has the old values (`S3: Ready For Implementation`, `S4: In Implementation`), so it has to be renamed before a run can move a ticket. The project workflows set Done on close and on merge.

- **Agreed.** Analysis is the work before implementation, and its kind depends on the tier: the interview for an L, the logic for an M, the plan for a unit. So S1 In Analysis means "the interview, the logic or the plan is being done", and S2 Ready for Implementation means it is done.
- **Built.** A unit moves S1 while it is planned, S2 once its plan is written, S3 while it is implemented, S4 while it is reviewed (S only), and S5 when it is merged (the project's workflows set that). The checkpoint before each step makes S2 a real stop: the run waits there for a yes, so the plan can be read first. The values are settings (`work.analysis_status`, `work.ready_status`, `work.started_status`, `work.review_status`), and so is the field's name (`work.status_field`).
- **Built.** `fugue work` starts only on a ticket that is `S0: To Do` (`work.todo_status`). A unit that is `S3: In Implementation` or `S4: In Review` can be continued when the developer says yes. Anything else is refused.
- **Open.** A better flow based on the status, such as continuing a ticket that is S2, is for later.
- **Agreed.** An L and an M are S1 while the interview or the logic runs and S2 once the M list or the units exist. An M is S3 on its first unit, S4 when its pull request is ready, S5 when merged. Not built.

## Parents and the backlog

- **Agreed.** An S or XS may have an M parent or none. An M may have an L parent, an Epic parent, or none. An L sits under an Epic or none.
- **Agreed.** A parent waits for its closed children, so work that is not part of a release is never filed under a release's L or Epic. Follow-ups from a review go to the `Backlog` milestone with no parent. See [Review and follow-ups](review-and-follow-ups.md).
- **Agreed.** When a relevant M is created later, backlog tickets can be moved under it. The developer: "Have them in the backlog, and when relevant M tickets get created they can be moved."

## Components

The developer said a ticket's behaviour through `work` is "defined by its Type, Size and Components". The type behaviours were discussed first. **Open.** What Components change has not been discussed yet. The old process allowed up to two Components on an M and exactly one on an S or XS.

## Model tiers

**Agreed.** Model optimisation comes later. For now the agents use mid-tier models. The developer's words: "we will stick to mid tiers like Sonnet 5.5 and Sol 6.2". How a role maps to a model is a setting that does not exist yet. The Folt process documents choose the tier per ticket from its size and difficulty, with small for the cheap work, and keep the mapping in the developer's own configuration outside the repository.
