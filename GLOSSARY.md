# Fugue glossary

Read this file first. Use defined terms exactly as written. Product meanings
remain unresolved until a Question defines them; do not infer them from proposals.

## A-Z index

- [adapter](#provider-adapter)
- [analysis batch](#analysis-batch)
- [approval](#approval)
- [artifact](#artifact)
- [authentication mode](#authentication-mode)
- [autonomy exceptions](#autonomy-exceptions)
- [batch](#batch)
- [blocked ticket](#blocked-ticket)
- [blocking finding](#blocking-finding)
- [campaign](#campaign)
- [capability](#capability)
- [chat component](#chat-component)
- [child](#child)
- [child proposal](#child-proposal)
- [choice prompt](#choice-prompt)
- [Component](#component)
- [conversation agent](#conversation-agent)
- [conversation attachment](#conversation-attachment)
- [conversation thread](#conversation-thread)
- [cool-down](#cool-down)
- [custom step](#custom-step)
- [decision](#decision)
- [delivery](#delivery)
- [Disposition](#disposition)
- [Epic](#epic)
- [experiment](#experiment)
- [feature branch](#feature-branch)
- [feature pull request](#feature-pull-request)
- [handoff](#handoff)
- [idea file](#idea-file)
- [incident](#incident)
- [integration merge](#integration-merge)
- [interaction request](#interaction-request)
- [interview](#interview)
- [interview record](#interview-record)
- [issue type](#issue-type)
- [line chooser](#line-chooser)
- [lookup agent](#lookup-agent)
- [milestone](#milestone)
- [model override](#model-override)
- [model tier](#model-tier)
- [multiple-choice prompt](#multiple-choice-prompt)
- [non-blocking finding](#non-blocking-finding)
- [operation](#operation)
- [orchestrator](#orchestrator)
- [parent](#parent)
- [prompt chooser](#prompt-chooser)
- [provider adapter](#provider-adapter)
- [provider fallback](#provider-fallback)
- [Question](#question)
- [ready to start](#ready-to-start)
- [reconcile](#reconcile)
- [repair limit](#repair-limit)
- [repository overview](#repository-overview)
- [repository lock](#repository-lock)
- [resolver](#resolver)
- [reviewer app](#reviewer-app)
- [reviewer identity](#reviewer-identity)
- [role](#role)
- [run](#run)
- [scenario](#scenario)
- [scope](#scope)
- [session](#session)
- [settlement record](#settlement-record)
- [Size](#size)
- [stack](#stack)
- [stage](#stage)
- [standalone unit](#standalone-unit)
- [stand-in](#stand-in)
- [Status](#status)
- [terminal layer](#terminal-layer)
- [ticket draft](#ticket-draft)
- [ticket lock](#ticket-lock)
- [transcript](#transcript)
- [unavailable provider](#unavailable-provider)
- [unfinished run](#unfinished-run)
- [usage record](#usage-record)
- [waiting for a decision](#waiting-for-a-decision)
- [work agent](#work-agent)
- [work item](#work-item)
- [worktree](#worktree)

## Process terms

### autonomy exceptions

Campaign-only overrides of ordinary developer decision and merge rules, defined in the development process. They do not change the product defaults.

Status: decided.

### blocking finding

A review finding that blocks a merge: a defect in code changed by the diff, with a concrete trigger reachable in an in-scope scenario or in ordinary use of the feature, a wrong result that matters (data loss, security hole, incorrect output or a crash in normal operation) and reproduction steps with inputs. The review contract defines the criteria.

Status: decided.

### campaign

Development of Fugue under prompt.md, with the explicit autonomy exceptions recorded in the development process.

Status: decided.

### child

An issue grouped under a parent through a native relationship. A parent cannot close until all children close; prerequisites use separate dependency links.

Status: decided.

### Component

The issue field describing affected areas after solution selection: Build, Dev Docs, Dev Tools, Source Code, Tests or User Docs. XS/S have exactly one, M up to two, L several represented by children, XL none.

Status: decided.

### Disposition

The issue field recording the outcome before closure: Abandoned, Answered, Developed, Duplicate, Invalid, Merged, Obsolete, Out of Scope, Released, Superseded, Withdrawn or Won't Do. It is distinct from Status.

Status: decided.

### Epic

A release grouping issue of Size XL. Its title is <version> - Fugue and its body contains only Objective. It has no Component and closes with Released after all children close.

Status: decided.

### incident

A report of an observed problem and its impact, with evidence and separate linked response work. The report is not the fix.

Status: decided.

### issue type

The native kind of work: Task, Bug, Feature, Question, Epic, Maintenance, Documentation, Incident or Test. Use the exact type in commit subjects.

Status: decided.

### milestone

The required release assignment on each ticket and PR: 0.1.0 for this release or Backlog for unscheduled work.

Status: decided.

### non-blocking finding

A review finding that never blocks a merge: hardening, rare or pathological timings, speculative misuse or style. A finding about an out-of-scope scenario is non-blocking by definition.

Status: decided.

### orchestrator

The role that investigates, publishes decisions and scopes, interprets CI, and delivers changes. Implementation and independent read-only review remain separate roles.

Status: decided.

### parent

An issue grouping children through native relationships. Derived work belongs under its Question; otherwise use an existing delivery group or release Epic #1 unless instructed otherwise. Grouping does not order dependencies.

Status: decided.

### Question

A decision issue whose answer is explicitly selected and recorded. L is always a Question and splits into M/S/XS children. Ordinary use requires developer selection; the campaign exceptions assign that role to Claude.

Status: decided.

### scenario

A numbered situation with an expected outcome that a scope lists as in scope or out of scope.

Status: decided.

### scoping

The short analysis of a ticket whose Size rule has the `scope` analysis depth, when its run starts. It is not a default: S and XS are analysed in full. It decides nothing: it derives the allowed files, scenarios and verification from the ticket, what its parent decided and the current code, and re-sizes the ticket to M when it does not fit.

Status: decided.

### trigger

One of four observable reasons to ask the developer during full analysis: materially ambiguous requirements, meaningfully different user-visible behaviour, a significant architectural commitment, or a destructive or hard-to-reverse change. The analysis records for each whether it fired and why.

Status: decided.

### policy selection

The recording of the recommendation as the selected solution by the Size rule, when its `selection` is `policy` and no trigger fired. It is made by the rule, never by an agent.

Status: decided.

### scope

The explicit boundaries of a ticket or selected implementation attachment, including allowed files, intended changes, exclusions and verification.

Status: decided.

### Size

The scope category XS, S, M, L or XL. XS and S have full analysis, shared in an analysis batch, and no review; M has full analysis, by its own agent, and review; L is a Question split into children, analysed with the developer and without review of its own; XL is a release Epic.

Status: decided.

### stack

A chain of pull requests in one repository, with the bottom targeting develop and each upper PR targeting the branch below. Each layer has its own ticket and worktree.

Status: decided.

### Status

The planning field with S0: To Do, S1: In Analysis, S3: Ready For Implementation, S4: In Implementation and S5: Done. XS/S/M/L use S0 -> S1 -> S3 -> S4 -> S5, and an XS or S that already carries its scope goes S0 -> S4 -> S5; XL uses S0 -> S4 -> S5. XL enters S4 when its first child does and never uses S1 or S3.

Status: decided.

### work item

A bounded ticket using Summary, Scope, Analysis, Solution and Details, distinct from release Epic Objective bodies and Incident reports.

Status: decided.

### worktree

A dedicated Git working directory for an issue branch. Concurrent implementation tickets must not share one worktree; the primary checkout is not an implementation workspace.

Status: decided.

## Product terms

### approval

a recorded decision bound to the exact head commit SHA of a pull request; invalid when the head differs.

Status: decided.

### artifact

a file produced or consumed by a run (findings, scope, diff, log, structured output), stored with a SHA-256 checksum.

Status: decided.

### authentication mode

how a provider call is authenticated and billed; one of `subscription_login` (the user's own sign-in to the unmodified provider CLI) or `api_key` (explicitly configured, metered).

Status: decided.

### analysis batch

one analyst call that analyses up to `limits.analysis_batch_size` ready S and XS tickets of a parent run together. Each ticket gets its own complete handoff, of the same shape and depth as an M's, validated on its own; a ticket whose handoff is missing or invalid is analysed again alone. Distinct from a batch.

Status: decided.

### batch

up to `work.batch_size` eligible units of an M that one `fugue run` plans, builds, pushes, reviews and checks together; the next batch is picked only after this one is Done. Distinct from an analysis batch.

Status: decided.

### blocked ticket

an open ticket with at least one open native blocker; distinct from the run state blocked.

Status: decided.

### capability

a feature a provider adapter declares (streaming_events, structured_output, session_resume, cancellation, read_only_mode, workspace_write_mode, usage_tokens, usage_cost_estimate).

Status: decided.

### chat component

the reusable conversation loop with streaming output, an input line, slash commands (`/help`, `/save PATH`, `/quit`) and a saved transcript; `/proceed` is an interview alias that confirms the end and starts analysis. The interview and the Question walkthrough's follow-up use it.

Status: decided.

### child proposal

The derived children shown for edit and confirmation before creation.

Status: unresolved.

### choice prompt

a decision point that presents labelled choices and returns a zero-based choice index, or no choice on cancellation. Confirmations use the same port with Yes and No choices.

Status: decided.

### conversation attachment

the `<N>-conversation.md` file uploaded by `fugue new` or `fugue question`: verbatim turns with strings matching known token patterns redacted. The creation form holds the final preview and decision; the Question form holds the mode and decision.

Status: decided.

### conversation agent

The agent the developer talks to about a run in its own conversation thread. It can read the run, ticket, code, worktree and agent logs while the run carries on.

Status: decided.

### conversation thread

The developer's messages and an agent's replies and tool actions in a run, with waiting messages delivered together in order when a reply ends. Its events stay in the run's local record.

Status: decided.

### cool-down

the interval after an unavailable result during which a later call tries other providers first.

Status: unresolved.

### custom step

A step the developer adds for one unit run. A custom agent step has a title, an instruction and read-only or write access. A custom command step has a name and a command that runs in the worktree.

Status: decided.

### decision

A question an agent raises at the end of its job. The developer answers decisions from an implementation agent or reviewer, and Fugue records them on the unit's ticket. For a resolver decision, Fugue first checks for an answer in the parent ticket texts and asks the developer if the lookup cannot supply a verified answer or the resolver repeats the decision.

Status: decided.

### delivery

What reaches the base branch through one branch, worktree and pull request. A delivery is either an M with its units or a standalone unit.

Status: decided.

### feature branch

the branch `feature/<N>-<slug>` that a `fugue run` of a parent (Question or Epic) #N creates once from the current head of the base branch and pushes. Every child starts from its current head, targets it with its pull request and is merged into it by an integration merge.

Status: decided.

### feature pull request

the single pull request from a parent's feature branch to the base branch, opened when every child is merged into the feature branch. Its merge always waits for the developer's approval of its exact head SHA and is never authorised by the run; after it merges, the children are closed.

Status: decided.

### handoff

the schema-validated structured input or output passed between roles at a stage boundary.

Status: decided.

### integration merge

the merge of a child's pull request into its parent's feature branch with a merge commit, at the exact head that passed CI and its required review. It does not close the child's issue.

Status: decided.

### experiment

A trial for a Question that runs commands in a throwaway copy of committed files with conventionally named environment files, private keys and credential files omitted. Example environment files are copied only if they contain no values. The experiment can install libraries through its sandbox, and its changes never enter the repository.

Status: decided.

### idea file

A numbered Markdown document attached to a Question that records the idea, what changed and why, decisions in force, decisions replaced or dropped, what was learned and what is open. The highest numbered file is current.

Status: decided.

### interaction request

what the analyst asks the person for during an interview, by kind: `single_choice`, `multiple_choice`, `confirmation`, `free_text` or `information`.

Status: decided.

### interview

the guided conversation between an analyst and a person (or a stand-in) that precedes the analysis of a Question.

Status: decided.

### interview record

the local state of one interview at `<state_dir>/interviews/<owner>__<name>__<N>.json`: turns, mode, status, usage; never uploaded as a whole.

Status: decided.

### line chooser

the choice prompt implementation that reads numbered answers from a line of input; Enter selects the default and q or end of input cancels.

Status: decided.

### model override

a per-run tier or explicit model identifier on the command line that outranks configuration.

Status: decided.

### model tier

one of small, medium or large; configuration maps it per provider to a model identifier.

Status: decided.

### multiple-choice prompt

a choice prompt that accepts several entries.

Status: decided.

### operation

one external mutation (GitHub, Git, filesystem outside the run store) recorded with an intent before and a result after, so a restart can reconcile.

Status: decided.

### prompt chooser

the terminal choice prompt implementation that uses arrow keys and Enter to select, Esc to cancel, and falls back to the line chooser when terminal startup fails.

Status: decided.

### provider adapter

the module that drives one provider's unmodified command-line tool as a child process and normalises its events, sessions and usage.

Also called adapter.

Status: decided.

### provider fallback

an ordered list of providers for one role, tried in order, whole calls only.

Status: unresolved.

### ready to start

an open ticket with no readiness problems, Status S0 or S3 (XS/S) or S3 (M/L), not a Question or XL, and no open blockers.

Status: decided.

### reconcile

compare recorded operation intents with the live external state after an interruption and reuse or complete existing objects instead of repeating them.

Status: decided.

### repair limit

the configured maximum number of repair attempts for one stage before a run stops for intervention.

Status: decided.

### repository lock

the cross-process lock held around the shared Git steps in the primary checkout.

Status: decided.

### repository overview

the single report of open tickets, pull requests and unfinished runs for the current repository, gathered without an agent.

Status: decided.

### lookup agent

The agent that answers a resolver decision using only the supplied parent ticket texts. Its answer needs a ticket number and an exact quote from that ticket.

Status: decided.

### resolver

the agent that edits conflicted files in a delivery's worktree, runs the repository's checks,
and reports that the conflicts are resolved, that it needs ticket context, or that it needs a
decision. Fugue owns the merge commit and push.

Status: decided.

### settlement record

The part of a delivery's merge commit message that says how each conflicted file was settled, records each decision's answer and source, and lists any unreadable parent tickets.

Status: decided.

### reviewer app

a private GitHub App registered to provide a reviewer identity, owned by a person or organization. Registration and local key storage do not themselves enable Fugue to post reviews as that app.

Status: decided.

### reviewer identity

the GitHub identity used to submit reviews, separate from the pull request author when configured as separate. Single-account mode uses the same identity and submits COMMENT reviews.

Status: decided.

### role

a named job for an agent in a run: analyst, implementer, reviewer, resolver, stand-in or conversation agent.

Status: decided.

### run

one execution of the workflow for one ticket, recorded in the run store with an id.

Status: decided.

### session

the provider-side conversation identifier a provider adapter retains so work can be resumed.

Status: decided.

### stand-in

the agent that answers in the person's place under `--automatic`, labelled automatic.

Status: decided.

### stage

a named step of a run (load, validate, analyse, select, prepare, implement, verify, deliver, monitor, review, repair, merge, close).

Status: decided.

### standalone unit

An XS or S with no M parent. It has either no parent or a parent that only groups it (an Epic or L). It is its own delivery, with its own branch and pull request.

Status: decided.

### terminal layer

the one module every command uses for styled status, tables, panels, Markdown and progress; it degrades to plain text when output is piped, captured, or `NO_COLOR` or `TERM=dumb` is set. Tables, panels and Markdown also degrade to plain text when the terminal width is below 60 columns.

Status: decided.

### ticket draft

the saved state of one `fugue new` conversation at `<state_dir>/drafts/<id>.json`: the ticket fields, who owns each field (person or analyst), the turns and the creation journal. It is not a ticket and holds no environment values or tokens.

Status: decided.

### ticket lock

the cross-process lock held for the whole run of one ticket.

Status: decided.

### transcript

the UTF-8 text file a chat session saves on request with `/save PATH`; it never overwrites an existing file.

Status: decided.

### unavailable provider

a provider whose call ended rate or usage limited, unreachable or not signed in, reported as a structured reason.

Status: unresolved.

### unfinished run

a run whose state is not completed.

Status: decided.

### usage record

tokens, elapsed time and, where the provider reports it, a cost estimate for one agent call; never presented as a bill.

Status: decided.

### waiting for a decision

an M/L ticket or Question with Analysis and no [Selected Solution], or a run in waiting_for_selection, waiting_for_decision or waiting_for_merge_approval.

Status: decided.

### work agent

An agent that does a run's step. The developer can connect to its conversation thread and send messages without changing its tools or access.

Status: decided.
