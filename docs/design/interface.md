# The interface

`fugue work N` opens a full-screen terminal interface when it runs in a terminal. Core owns conversation rules, agent holds and step changes. The screen renders reported events and run activity, collects input and sends it to core.

## Modes

**Built.**

- **The screen** is the default in a terminal. It is built with Textual.
- **`--headless`** (or `FUGUE_HEADLESS`) prints progress as lines instead. The developer asked for it as "an option called HEADLESS, this is without tui". It is also used with `--quiet` and whenever stdin or stdout is not a terminal, so scripts and continuous integration never open the screen.
- **`--quiet`** shows no progress, only the final line. Questions are still asked, because the flow cannot go on without an answer.
- **`--auto`** answers run questions tagged as permissions. Talk still requires the developer to confirm outward actions, step changes and custom commands.
- **`--project N`** sets the project for the ticket's status for one run.

## The screen

The developer's first brief: a Github Ticket window, an AI log window ("this can be for later"), a Checklist window that "shows everything there is for this workflow", a status bar at the bottom "showing the current step", the checklist controllable through shortcuts, and on each window "a smaller floating window that calls for actions from the user". The windows are to share one class through inheritance.

**Built.**

```text
+--------------------------------------------------------------------------+
| Header: fugue work #N                                                    |
+--------------------+-----------------------------------------------------+
| Checklist (c)      | Ticket | STDOUT | STDERR | AI | Talk                 |
|  v Read the ticket |-----------------------------------------------------|
|  v Move the status |  the page in front, one at a time                   |
|  * Prepare ...     |                                                     |
|  o Run the gate    |                                                     |
|     o ruff check   |                                                     |
+--------------------+-----------------------------------------------------+
| Action needed: the question, its body, and its answers                   |
+--------------------------------------------------------------------------+
| Status bar: Running | Held: Plan | Step 3 of 5 | Working: ...             |
| Footer: the keys                                                         |
+--------------------------------------------------------------------------+
```

- **One class for all windows.** `Window` gives the checklist, ticket, log, AI and Talk windows a common frame, title and key. The app routes events to the windows that display them.
- **Pages.** Ticket, STDOUT, STDERR, AI and Talk are tabs, one in front at a time. The checklist stays at the side. The windows stay mounted to receive events while another page is in front.
- **A dot marks a page** that got something while it was out of sight, until it is opened.
- **Three outputs.** The developer: "There is 3 different outputs: STDERR, STDOUT, AIOUT. These are all separate log windows." Process output and Fugue's own notes go to STDOUT, warnings and failures to STDERR, agent output to the AI window.

### Checklist

Shows every step of the flow from the start: pending, running with a spinner, done or failed, with the step's detail. A step made of parts, such as a gate's checks, lists them indented under it. The developer asked for this: "Speaking of gates, they need to also be shown in the check list".

- **Built.** The checklist starts with the steps every ticket has and takes the ticket's pipeline when its Size is known (`OutlineChanged`). Confirmed unit step changes and added verification update the same checklist through `UnitStepsChanged`, which carries the revised outline and preserves the state of steps that already ran.
- The position in the status bar ("step 3 of 5") follows the checklist.
- **Built.** Sub-steps. A step lists the real operations it is made of (an API call, a git command, a gate check, an agent job) as parts, before it runs. A step with one operation has none, so nothing is listed only to look busy. Collapsed, the checklist shows the parts of the step that is running and of a step that failed; `s` expands it to show the parts of every step. A step that runs again, because a fix goes back to the implementation, says which round it is in and starts its parts over. The parts are events (`PartStarted`, `PartFinished`) so the run record has them too.

### Ticket window

**Built.** The ticket as GitHub has it, and under it a **Project** panel with every field the project has for that ticket. The developer asked for "status, size, type, priority, component, disposition, milestone, assignee". The first eight are listed in that order and the rest follow in the project's own order. When the run moves the status, the Status line changes to the new value.

### AI window

**Built.** Several agents can run in one flow, so the window has a vertical list of agents on the left and the log of the selected one on the right. The developer: "a separate vertical bar in the ai window so that i can switch between what was done".

- Each agent has a line with a spinner while running, a tick or a cross when it ends, its role under its name, and a yellow dot when it wrote while another agent was in front. An agent appears when the first event names it.
- Each agent's log is a column of lines that wrap at the real width, follows new lines while it is at the bottom, and stays put once scrolled up. It keeps the newest 5,000 lines.
- The window gets the accent border when focus is anywhere inside it.

### Talk

**Built.** `m` opens the conversation agent's thread from outside AI. With an agent selected on the AI page, `m` opens that work agent's own thread. A flow can also bring Talk to the front with a purpose. The writing box sends to the thread in front and stays usable while the agent replies. Talk marks waiting messages until core reports their delivery, keeps partial replies marked after an interrupt and shows a work agent's state, including read-only follow-up after it finishes.

Developer messages and agent replies are boxes titled with who wrote them, and replies are drawn as Markdown. Each tool action is a closed one-line box that a click, or Enter while it has focus, opens to show the input and the result. A click leaves the focus where it was, and opening a box keeps the scroll position of a developer reading older lines. A tool cut off before it returned says there is no result. Notices and endings are plain lines.

Conversation agent questions appear inline with choices or grouped fields where applicable. The developer can use those controls or answer with text in the writing box. A withdrawn question remains visible as unanswered. When a run question arrives during Talk, the screen shows a notice and leaves focus where it is. Escape leaves the writing box and `r` opens the run's original question with its choices and default. The draft stays in Talk.

The status bar on every page uses core's `RunActivity` to show the run state, step and position, working agents, held agents and a worktree held by the conversation. Finished and failed runs keep Talk available for read-only follow-up. A failure still displays the error screen. Closing the screen stops active work, closes kept sessions and records a Stopped run when applicable. Commits and uncommitted files stay in the worktree.

### Keys

| Key | Does |
| --- | --- |
| `c` | show or hide the checklist |
| `s` | show or hide the sub-steps of every step in the checklist |
| `t`, `o`, `e`, `a` | bring a page to the front and focus it |
| `m` | open Talk with the conversation agent or the selected work agent on the AI page |
| Shift+H, Shift+L | focus the checklist, focus the page in front |
| Shift+J, Shift+K | next page, previous page |
| arrows, PageUp, PageDown, `j`, `k` | scroll the focused window |
| Tab, Shift+Tab | move focus |
| `r` | call up the question the run is waiting on |
| Escape | put an open question away, or bring it back |
| `q` | quit |
| In the AI window: up, down (or `k`, `j`) | switch agent |
| In the AI window: `[` and `]` | previous and next agent from anywhere in the window |
| In the AI window: right (`l`), left (`h`) | into the log, back to the list |
| In the AI window: PageUp, PageDown | scroll the log from the list |
| In Talk: Enter, Ctrl+J | send the draft, add a line |
| In Talk: Ctrl+T | interrupt the current reply |
| In Talk: Ctrl+G or `/end` | end the conversation agent's thread or leave a work agent's thread for the AI page |
| In Talk: Ctrl+R or `/resume` | hand back a held work agent |

The developer first found only the mouse worked to select a window, and asked for "shift+hjkl", and later for arrow keys in the AI window.

## Questions

The developer: "we need to give the agents tools to interact with the user", and the questions must be a window at the bottom, not a pop-up in the middle: "I dont want it in the middle of the screen, i want it to be like a separate window at the bottom. Remember this will also have other types of questions, so make the Body and text easy to be changed."

**Built.** A question is a model with `text`, a Markdown `body` to read first, `tags` and `asked_by`. There are four kinds. An `Answer` contains `values`, an `other` flag for free text in an answer that can have choices, and one answer per field for a form. The `typed_message` flag marks text sent as a conversation message instead of entered through the question's controls.

| Kind | Control | Keys |
| --- | --- | --- |
| Ask | one of several, as buttons that wrap onto more rows | left, right, Enter, the first letter of an option, down to the Other field |
| Select | a tick list | up, down, Space to tick, Enter to confirm, down to the Other field |
| Chat | a text box | Enter sends, Ctrl+J adds a line |
| Form | a window of its own that covers most of the screen, with the questions in a scrolling area and a separate Submit button | Tab, Shift+Tab, Ctrl+S, and answering one moves to the next |

- **Other.** An Ask or a Select can offer an Other option: a text field the developer writes in directly, which counts as chosen once it has text. The developer: "basically a text field the user can directly write in and that to be a dynamic selected option".
- **Form.** The developer: "a GROUP of questions to be asked, where the user can basically scroll through the questions in a group and submit all at once." It has its own window, "for the other types i guess they can stay at the bottom". "For the form i want a separate Submit button, that's how we finish it off."
- The question window has three parts, the text, the body and the answers, each set only from the question, so a new kind of question changes one method.
- The buttons have a rounded outline, muted until focused, with the letter that picks an answer underlined when no earlier answer uses it.

### Tags

- `PERMISSION`: the question only asks leave to go on. An automatic run answers it with its default, so such a question must default to yes. The developer: "We need a tag on questions, so that anything that is purely a permission can get skipped by this."
- `HOLD`: the run waits on the question quietly. The screen does not open it by itself, and the developer calls it up with `r`.

## Diagrams

**Built.** Flows are Mermaid text, in a fenced block, and Mermaid is the single source. The developer's first thought was Mermaid, and the question was how far it is supported.

- **GitHub** draws a fenced `mermaid` block itself in issues, discussions, pull requests, wikis and Markdown files. GitHub's documentation does not state which Mermaid version it runs. It says to post a block containing only `info` to find out, which is not done yet. Third-party Mermaid plugins can cause errors. A client that reads the ticket through the API gets the text and not a picture, which is what Fugue stores.
- **The terminal** draws the same text with `termaid` (0.14.1, MIT, pure Python, no dependencies, 18 diagram types), added as a dependency after the developer ran it on `flows.md` and it loaded. `MarkdownBody` in `cli/views/markdown.py` splits a body at its Mermaid blocks, so prose goes through Rich's Markdown as before and each diagram is drawn as text. It is used for ticket bodies, question bodies, form bodies and the headless output.
- **Fit.** A diagram is drawn compactly, with no empty lines inside the boxes, and the spacing and label widths are tightened step by step until it fits the window. Squeezing past that only garbles the lines, so a diagram that still does not fit, or cannot be read, is shown as its source with a note to hide the checklist (`c`) or read it on GitHub. A window is laid out again when it is resized.
- **A safe subset** for the agents: `flowchart TD`, `stateDiagram-v2` and `sequenceDiagram`, short labels, about 20 nodes, no links, click handlers or styling. This is in the logic agent's prompt and the logic template.
- **Open.** The Mermaid version on GitHub. A syntax check that the text is valid for GitHub's Mermaid and not only for `termaid`: the real check needs Mermaid's own command line with a browser, which is heavy.

Alternatives considered and dropped: diagrams drawn by hand in ASCII by the agent (error-prone, and a second copy of the same information), PlantUML, Graphviz and D2 (GitHub does not draw them in issues), and images or SVG (an upload, and not text).

## Run states

The developer: "There is 3 states: Running, Stopped, Finished. When stopped i can click R to bring up the question i clicked NO to, i can continue clicking No as many times as i want, the only time we mark a Finished run is if it finished OR if we force finish it outside with a command (we dont have this yet its for later). There will also be other ways to stop a run so that is also something you need to keep in mind."

**Built.**

- A run is **Running**, **Stopped** or **Finished**, and nothing else. Every run event says which state it leaves the run in.
- **Finished** only by finishing. A force-finish command from outside is for later.
- **Stopped** records its reason, including a declined question, a failed step or the screen closing during active work. The screen renders a failed stop as Failed.
- A declined stop keeps the question: `r` brings it up and the developer can say no again as often as they like. A failed stop has nothing to answer.
- Closing the screen while stopped leaves the run Stopped. The command prints "Stopped before X. Run the command again to continue." and exits with code 1.

## Events

Core never prints. It reports these events, each stamped with the run id and the flow and recorded.

- Steps: `StepStarted`, `StepFinished`, `StepFailed`, and for the parts of a step `PartStarted` and `PartFinished`.
- Run: `RunStarted`, `RunResumed`, `RunStopped` (with a reason and a message), `RunFinished`.
- Content: `TicketRead`, `TicketDetails`, `StatusMoved`, `WorktreeReady`, `OutlineChanged`, `Message`, `Output` (stream `stdout`, `stderr` or `ai`, and the agent's name), `AgentStarted`, `AgentFinished`, `Answered`.
- Talk: `ConversationOpened` carries a flow's purpose. `ConversationMessage` queues a message in the display and `ConversationMessagesDelivered` clears the waiting mark on the oldest delivered messages. `ConversationOutput` carries visible text, tool actions with their title, input and result, and Fugue's notices about confirmed actions. `ConversationReply`, `ConversationInterrupt` and `ConversationEnded` describe turn and thread outcomes.
- Questions and changes: `ConversationQuestion` and `ConversationAnswer` share a question id and an absent answer marks a withdrawal. `AgentHoldChanged` reports holds and hand-backs. `ConversationWorktreeChanged` reports edits and commits. `PullRequestReady` identifies the run's pull request. `UnitStepsChanged` carries the unit's revised schedule as well as its outline.

## Reporters

- **The terminal screen's reporter** forwards events to the app and can hold a run question for later. It declares direct conversation input and keeps successful work sessions until screen teardown. The app sends Talk input to the active core thread.
- **The headless reporter** prints with Rich and prompts for all four kinds of run question. A choice can be typed in full or by its first letters. A flow-opened conversation uses `read_conversation` to show replies or questions and collect one text response at a time. End of input or unavailable terminal input stops it as an unanswered question. Line-by-line mode offers only flow-opened conversations. A declined run question ends the process.
- **A silent reporter** answers ordinary questions with their defaults and reports that conversation input is unavailable.
- **The run reporter** wraps the interface reporter and forwards its capabilities. It stamps events, lets core observe them, records them locally when enabled and forwards them to the interface. It answers tagged run permission questions automatically with `--auto`. Talk confirmations go through the conversation thread.
