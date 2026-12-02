# Agents

## The roles

There are six agent roles. Four analyse, one implements, one reviews. The developer named the three analysis agents: "1. Interviewer (walks through and explores with the user about ideas), 2. Logic Builder (creates logic based on what was decided on L, creates a few versions, the USER checks again, but mainly just picks), 3. Implementation Analysers (more concise, doesn't explore that much, it READS THE LOGIC, and sees which files and how it needs to be updated and creates a detailed plan for it). Then the Implementation agent reads it and develops."

| Role | Setting name | Tier | Reads | Writes | May ask the developer |
| --- | --- | --- | --- | --- | --- |
| Interview | `interview` | L | the ticket, code, the project's decisions | the record, the decisions, a proposal of M tickets | yes, all the time |
| Logic (the analysis agent) | `logic` | M | the M ticket, the tickets it builds on, code | versions as `logic_<n>.md` files and the Analysis | yes, one question at a time |
| Delegator | `delegator` | M | the M ticket and its Solution | a list of unit tickets | never |
| Plan | `plan` | S, XS | the ticket, the cited logic, code | the unit's plan | never |
| Implementation | `implementation` | S, XS | the ticket and the plan (read from the ticket) | code and its commits | never |
| Reviewer | `reviewer` | S | the unit's diff, the ticket, the plan, the CI result | findings | never |

**Built: the Delegator.** A sixth role. After an M's logic is decided, a separate agent called the Delegator splits the M into concise units (S and XS), and writes each unit's ticket in the implementation unit specification's format, with `Agreed in #<M>` constraint ids. Down the line it also splits an L ticket into M tickets. This takes over the "proposal of S and XS tickets" from the Logic agent and the "proposal of M tickets" from the Interview agent, so that those two only decide and the Delegator only splits. Its prompt, its setting (`agents.delegator`) and its use of the unit templates are written for the M flow. Splitting an L ticket into M tickets is not built.

**Built.** The prompts, the templates and the roles exist, and so do the job and the runner. **Open.** Nothing sends a prompt to a model yet: the adapters for the Claude and Codex SDKs are not built.

## What an agent is told

An agent's instructions are four layers, in this order. The first two are always there.

1. **`system.md`**: general rules for writing and communicating with the developer, the same for every agent.
2. **The role prompt**: `agents/<role>.md`.
3. **The developer's own guidance** for that role, if they set one, under a heading `## Additional guidance` and inside `<additional_guidance>` tags. It adds to the instructions and never replaces them.
4. **The template** the output must follow, which comes with the job.

The prompts are general on purpose, so they can be reused, and they name no project. The developer's words: "These are supposed to be generic for reuse not specific. I want each agent to have a configurable prompt, aka we can attach extra guidance on top of these general ones (They always stay as a system prompt in a way)."

**Built.** The guidance is a setting: `agents.interview`, `agents.logic`, `agents.delegator`, `agents.plan`, `agents.implementation` and `agents.reviewer`, each the path of a Markdown file. A relative path is from the repository root, and a missing file is an error. They are not local-only: they can be set globally.

### What system.md says

- The reader did not watch the work, so the writing has to stand on its own. Give just enough context.
- Lead with the outcome. Readable beats short: choose what to include, and never compress into fragments, abbreviations or arrow chains. One idea to a sentence, paragraphs of three lines or fewer, one term for one thing, no invented labels.
- Say what is true: fact and inference apart, nothing invented, exact places as `path:line`, partial work never presented as complete, conflicts in the instructions surfaced.
- Use the project's glossary exactly, and list a missing term as unresolved.
- Match the form to the question. Write each paragraph and list item as one line. No emojis. A code comment only states a constraint the code cannot show.
- In anything published (tickets, comments, pull requests, commit messages) name roles and never a tool, a model or a provider.
- Follow a given template exactly.

### What each prompt adds

- **Interview.** Probe intent, users, boundaries, failure cases, constraints and the code and libraries touched. Pick the control that fits each question. Offer three to five directions, then signal readiness. Return the record, the decisions as constraints with ids, and the proposed M tickets. Propose M tickets only.
- **Logic (the analysis agent).** Build the logic around flows and diagrams. Offer two to four complete versions, each a file of its own with its flow, rules, edge cases, numbered constraints and cost, and compare them in the Analysis. Recommend one. Never select. Ask the developer only about a point that changes the logic. Write an idea or a note from the developer as a new version and never rewrite an earlier one. Reuse earlier logic by naming the ticket and the constraint number. For a bug, explain the logic gap in each version.
- **Delegator.** Split the accepted logic into units, each one aspect, XS or S, with tests in the unit they cover. Cite constraints by number and copy every edge case into the unit that owns it. Write behaviour and no code or paths. Order the units by what they need. Ask nothing.
- **Plan.** Brief. Find where the change is expected and the project's existing way of doing it. Say what each place changes to. Every statement is checked and exact, and nothing is optional or left unverified. Add the edge cases that could be missed, when there are any, and backwards compatibility only when the M or L ticket or their logic calls for it. Name what must not change. Verification covers every item of the ticket's Expected Behavior Example, every edge case and every compatibility item. For an XS, the changes, the edge cases when there are any, and the verification. Promote one level when logic is missing, and stop.
- **Implementation.** Make the change the ticket and the plan describe. The plan's places are a starting point and not a limit: change what the work needs and list the extra files in the final message. Stop only for a decision that is not yours. Simplest code that makes the scenarios hold. See a new test fail before the change and pass after. Protect changes you did not make, and run no destructive command. Leave commits and the gate to the orchestrator. Work on the branch and in the worktree given, and build on earlier units' commits.
- **Reviewer.** Review only the unit's commits. Read the diff, the ticket, the plan and the CI result as given. Check each hunk and the function around it. Verify every finding before reporting it. Two kinds of finding. See [Review and follow-ups](review-and-follow-ups.md).

The prompts were improved from a comparison with published ones: OpenAI's Codex prompt and prompting guide, the extracted Claude Code prompts, two published code-review agents, and Anthropic's prompting guide. What was adopted: "readable beats short", read before claiming, find the project's existing conventions, protect others' work, simplest code that makes the scenarios hold, verify findings as confirmed, plausible or refuted, say what to do and not only what not to do, and wrap injected content in tags.

## Tools for asking the developer

**Built (core), Open (adapters).** An agent that may ask uses tools that show a question in whichever interface runs the flow. They are defined once, apart from any agent, as a name, a description, a JSON schema and a function. An adapter for an agent SDK wraps each one. The developer: "We need to give the agents tools to interact with the user. For example Analysis agents should have the ability to prompt the user for questions, that's why we have the UI so that is KEY."

| Tool | Question shown | Answer returned |
| --- | --- | --- |
| `ask_user` | pick one of several, with an optional Other field | the choice, and whether the developer typed it |
| `select_from` | tick any number, with an optional Other field | the list, and whether the last was typed |
| `ask_user_to_write` | free text | the text |
| `ask_user_form` | several related questions, answered together | an object keyed by each field's name |
| `tell_user` | something to read and acknowledge | acknowledged |
| `ready_to_analyse` | "Start the analysis?", default no | proceed or keep talking |

- The interview agent gets all six. The logic agent gets the first four. The plan, implementation and reviewer agents get none.
- A bad call returns an error the agent can read and fix. A limit on questions can be set, and past it a tool tells the agent to signal readiness.
- The screen labels each question with who is asking ("interview asks").
- The old Fugue interview used the same kinds of request: select, checkbox, confirmation, typed answer and information. They map to Ask, Select, Ask with yes and no, Chat and Ask with a single `ok`.

**Open.** Claude takes in-process tools. Codex would need a small local MCP bridge to the running screen. The interview and logic roles are to run on Claude first. **Open.** The logic agent also needs read-only tools to find and read related tickets, so it can find earlier logic to build on. They need the GitHub layer's search and sub-issue reads.

## What the SDKs provide

Checked against the installed SDKs and their documentation, not from memory.

- **Claude Agent SDK 0.2.189** drives the Claude Code process, so it brings Claude Code's built-in tools: Read, Edit, Bash, Glob, Grep, LSP, NotebookEdit, subagents and plan-mode tools, among others. Control comes from `tools` and `disallowed_tools` (which built-ins exist), `allowed_tools` (pre-approval), `permission_mode` (`default`, `acceptEdits`, `plan`, `bypassPermissions`, `dontAsk`, `auto`), `can_use_tool` and `hooks` (inspect or block each call), `sandbox`, `cwd`, `mcp_servers` (in-process custom tools as `mcp__<server>__<tool>`), `output_format` (a JSON schema, for typed results), `agents` and `max_turns`. Under `bypassPermissions`, `allowed_tools` restricts nothing, so use `disallowed_tools`.
- **OpenAI Codex SDK (`openai-codex` 0.172.0)** drives the local Codex app-server, which has its own built-in shell and patch tools. The SDK offers `Sandbox` (`read_only`, `workspace_write`, `full_access`), `ApprovalMode` (`deny_all`, `auto_review`), `cwd`, `developer_instructions` and a per-turn `output_schema`. There is no per-tool selection in the surface inspected.
- **PydanticAI's `claude-agent:` model** switches Claude Code's own tools, settings, skills and MCP servers off, and only PydanticAI function tools reach the model. A Claude agent through it could not read a file or run a command unless the tools were written. **Agreed.** Agents therefore run through the SDKs directly, behind Fugue's own interface. PydanticAI stays out of agent runs. pydantic-graph stays for the flows.

What each role would get:

| Role | Claude SDK | Codex SDK |
| --- | --- | --- |
| Interview, logic, plan, reviewer | Read, Glob, Grep, LSP, read-only git; Edit, Write and other Bash hidden | `Sandbox.read_only` |
| Implementation | Read, Edit, Write, Glob, Grep, Bash in the worktree; a hook refuses `git commit`, `git push` and `gh` | `workspace_write` with `deny_all` |

"No commits" is enforced with a hook and not only the prompt, because a prompt can be ignored. Codex has no hook equivalent that was found. A worktree's git data lives outside its folder, so the sandbox may already block commits. That is untested.

## The agent interface

**Built (the interface and the runner), not built (the SDK adapters).** The developer: "make the code such that all of the logic is separate from which agent uses it ... something easy like claude.run(Logic) (Very VERY rough example do not use)". The shape:

- A **job** names its role, its input, the template its output must follow and whether it may write.
- An **agent adapter** runs a job on one SDK and returns the typed result.
- **Configuration** picks the adapter per role, so Claude or Codex can take any role. **Agreed.** By default Claude takes the analysis roles (interview, logic, plan) and Codex takes the implementation and the reviewer. The setting that overrides it is not built.
- **Built.** `Job` (role, name, instructions, input, folder, access, template, tools, model, limits), `AgentAdapter` and `AgentSession` (a session keeps the conversation, so a wrong answer is corrected in the same session), `AgentRunner` and `FakeAdapter` (a script for tests, never chosen by a setting) are in `core/agents/`.
- **Built.** `ClaudeAdapter` runs a job on the Claude Agent SDK, with the login Claude Code already has. A session is one `ClaudeSDKClient`, so a correction is sent in the same conversation. A read-only job gets Read, Glob, Grep and Bash limited to read-only git and `ls`, with `dontAsk` so anything else is refused; a job that may write also gets Edit, Write and Bash, with a hook that refuses `git push` and `gh`. Fugue's own tools reach it as an in-process MCP server. The user's own Claude settings are not loaded (only the repository's), and the co-author line and the pull request footer are turned off. What it does shows in the AI window as text and `▸ tool` lines. Tried for real: a read-only job could not run `touch`.
- **Built.** `CodexAdapter` runs a job on the OpenAI Codex SDK with the login Codex already has (it checks the account first and says to run `codex login`). A job that may only read gets the read-only sandbox, and one that may write gets `workspace-write` (the worktree), both with approvals denied. A turn that is cancelled by a timeout is interrupted. What it does shows in the AI window as its messages, `▸ command` lines and `▸ changed N files`.
- **Found, tried for real.** In the `workspace-write` sandbox Codex could edit files and `git add`, but a commit failed with `Read-only file system` on the worktree's own Git data (`.git/worktrees/<name>/index.lock`), because a worktree keeps its Git data outside its folder. A job has a `writable` list of extra folders; for a commit on `<type>/<N>-slug` they are the worktree's Git data, `.git/objects`, and the branch's `refs/heads/<type>` and `logs/refs/heads/<type>` folders. With those the commit worked. They are the narrowest folders that work, and they let the agent move another branch of the same kind: Fugue's check covers the branch it works on only.
- **Found, tried for real.** The same sandbox has no network: a request got no answer and `git ls-remote` failed with `Could not resolve host`. So Codex cannot push to GitHub, which is what stops it, since Codex has no hook to refuse one command. It also cannot download packages, so it works with the environment that exists and cannot run a test suite that needs one; the CI after the push is what finds that.
- **Built.** Fugue's own tools reach an agent as an MCP server it starts (`core/agents/toolsets.py`). Codex cannot take a tool defined in Fugue's process (its client only handles approvals), but it can start a server from its settings, and a server's tools can be approved in advance (`default_tools_approval_mode`), which is needed because approvals are denied. The token reaches the server through `env_vars` and is never written into the settings. A server is started for one repository and one pull request, so the agent cannot reach another. The reviewer's server has `list_threads`, `reply` (as the reviewer app), `resolve_thread` and `submit_review` (a request-changes review with one comment on each line, each starting with **Blocking**, or an approval with no comments). The author's server has `list_threads` and `reply` (as the author's account). Neither can merge, close or push, and neither may write the name of an AI tool, model or provider.
- **Built.** The implementation job (`SdkUnitAgents.implement`): Codex gets the ticket, the plan read from the unit's ticket artifact, the commit rules (the subject prefix, 72 characters, a Summary, no co-author line, no AI names) and, in a later round, what to fix. It implements, runs what the plan lists, commits in small focused commits and leaves nothing uncommitted. Each round is its own agent in the AI window (`implementation`, `implementation 2`). Once there is a pull request it also gets the author's tools and is told to check that a finding is valid before it acts, and to reply under it with the reason when it is not. Tried for real on a test ticket with the Claude plan: Codex wrote tests first, implemented, committed with the right subject and a Summary and Changes body, and Fugue's check, the gate, the push, the pull request and the wait for CI followed.
- **Built.** The review job (`SdkUnitAgents.review`): Codex gets the ticket, the plan, the unit's diff and the pull request number, with read-only access and the reviewer's tools. It calls `list_threads` first, resolves a finding the new code fixes, judges a reason the implementation gave (agree and resolve, or answer and leave it open), posts new blocking findings in one review, and approves when nothing blocks. It ends with an answer in a review template (Blocking, Non-blocking, Outside the change). What blocks is read back from the pull request: the conversations that start with **Blocking** and are still open. Non-blocking findings are never posted: they go to the implementation together with the blocking ones, and when nothing blocks they are reported and wait to be filed, which is not built. Tried for real: a clean unit was approved as `fugue-reviewer`, and a seeded false finding on correct code was checked by the implementation, which ran the code, replied under it with the evidence and changed nothing, and then the reviewer agreed, resolved the conversation and approved.
- **Built.** The plan job (`SdkUnitAgents.plan`): Claude reads the ticket, the parent M ticket, which holds the logic, and the code, and returns the plan in the plan template; Fugue saves it as the `plan.md` artifact (type plan) on the unit's ticket, edits it in place when the plan is made again. An answer that starts with `PROMOTE` skips the template and stops the run with the evidence, because promotion is not built. Tried for real on a test ticket.
- **Built.** The runner checks an answer against the job's template. A wrong answer is sent back with what is missing, up to three times, and then the job fails with an `AgentError`. A job that does not answer within its timeout fails too.
- The result is checked against the template with `Template.missing`, and an answer that fails can be sent back to be fixed.
- Started and finished agents and their output go to the reporter as `AgentStarted`, `AgentFinished` and `Output(stream="ai", agent=...)`, which the AI window shows.

## Outputs: responses and artifacts

The developer's definition: "a RESPONSE and an ARTIFACT. Response: directly for the user's eyes, nicely formatted, easy to read, give just the right context, not too much not too little. This is the ticket body. Artifact: these are solution files, meant for agent-to-agent communication to give pass down instructions." The templates are mandatory and not adjustable for now: "templates the agent HAS TO FOLLOW".

**Built.** They are Markdown files in `src/fugue/prompts/`, loaded by `core/agents/prompts.py`. `Template.missing(answer)` lists the headings an answer lacks or has out of order. A heading with a placeholder repeats one or more times (a version, an option). A heading marked `<!-- optional -->` may be left out.

### Responses

- `responses/ticket-format/<type>.md`: how a ticket is created. `feature`, `bug`, `maintenance` (M); `task`, `test`, `documentation` (S, XS); `question`, `incident` (L). The M and L templates hold Summary and Scope and leave Analysis, Solution and Details as placeholders for an agent to fill. The M templates have `Builds on` and `Agreed in #<L>`. The Bug template has **The logic gap** and **Example fixes**. The unit templates follow the implementation unit specification instead: Summary (a sentence on the change, then one line each for Existing behavior, New behavior, Who benefits and Impact on existing use, which says None when nothing changes), an `Agreed in #<M>` section with the constraint ids and a short line for each, Target (Action, Type, Location), Work To Be Done (the sections that fit the target, deltas only), Expected Behavior Example. It has no Details section: the plan is attached to the ticket as `plan.md`, and the implementation agent finds it there by name. A section that does not apply is removed, never written as not applicable.
- `responses/question.md`: what the interview adds to an L ticket. The same decision sentence, where we are, directions, recommendation. Solution has the decision, who selected, the **agreed constraints with ids**, consequences. An optional Children table lists the M tickets with the logic each builds on and the constraints it carries.

### Artifacts

- `responses/analysis.md`: the Analysis the analysis agent writes on an M ticket: the decision, where we are, a table that compares the versions, and the recommendation.
- `artifacts/version.md`: one version of an M's logic, attached as `logic_<n>.md`: Flow (Mermaid), Rules, Edge and failure cases, Constraints (numbered) and Cost.
- `artifacts/plan.md`: the unit's plan, the agent-facing technical details of the unit's ticket, attached to it. Context (the files the implementer opens), Changes (one checked place per entry, citing the Work To Be Done item, where it is expected and not a limit), Edge cases (only when there are any), Backwards compatibility (only when the M or L ticket or their logic calls for it), Do not change (only when something depends on it), Verification (command, expected output, and which expected behavior example, edge case or compatibility item it proves). It has no opening line naming the ticket.


## Research behind the templates

The structure of the plan, the logic response and the Question response was checked against published formats. What informed the choices: OpenAI's execution-plan format (self-contained, observable acceptance, explicit repository context), GitHub Spec Kit and Kiro specs (scenarios with ids that trace to checks), GitHub's study of agent files (commands first, examples over explanations, three-tier boundaries), Anthropic's multi-agent write-up (a brief needs an objective, an output format, tool guidance and boundaries), MADR and Y-statements (a decision stated in one sentence, drivers, consequences), and Google-style design documents (real alternatives, including doing nothing).

The developer rejected one element: the list of allowed files. And added one rule that governs all of it: the ticket and the file must not duplicate each other.
