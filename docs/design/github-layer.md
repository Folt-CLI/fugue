# The GitHub layer

## The class

**Built.** `Github()` reads the repository from the `origin` remote of the current directory and the token from `GITHUB_TOKEN`. It exposes areas, so that `github.issue.get(246)` is all it takes. The developer asked for it to be "EASY to use".

| Area | What it does |
| --- | --- |
| `github.issue` | get, list, create, edit, comment, comments, close (with not planned), reopen |
| `github.field` | list the organisation's issue fields (Disposition, Priority, Component, Effort), set one on an issue by option name. GitHub writes them through the issue and not through the project, so `project set` routes them here |
| `github.artifact` | list, get, find by name, create, update in place and put (create or edit) the documents attached to an issue: GitHub's issue artifacts, in public preview. A unit's plan is a `plan` artifact and an M's logic a `generic` one, so agents pass information through the tickets. Every edit is kept as a version |
| `github.review` | submit a review with a comment on each line, plain comments, the conversations of a pull request, replies and resolving. Reviews and the reviewer's replies are posted as the reviewer app; the implementation's replies and the resolving use the token's own account |
| `github.pr` | get, list, resolve a pull request from head and base, create (with draft), edit, close, reopen, comment, comments, merge, checks |
| `github.label` | list, create and the other label operations |
| `github.branch` | list, delete, default |
| `github.repo` | information about the repository |
| `github.project` | list, get, fields, overview, items, table, item, details, add, set, clear, remove |

The same operations are available as `fugue github issue|pr|label|branch|repo|project ...`, thin commands with Rich output. They exist for the developer's own use: "an abstraction of the Github class to turn into commands". The developer asked for everything that might be needed: "create everything we might need for github".

A failed request becomes a `GitHubError` with a message that names the subject. When the token is a classic one without the project scopes, GitHub answers 404, and Fugue says which scope is missing.

## Projects

Projects are "the main use case, they are the focus along with issues". They are read as raw JSON from `/orgs/{org}/projectsV2/...`, because githubkit does not accept the multi-select field type. Writes go through the same route. A field is read by name and set by option name, and `set` returns the field's real name and new value.

The real project is number 2 of the `Folt-CLI` organisation. Its fields, as read: Assignees, Status, Milestone, Repository, Type, Reviewers, Parent issue, Sub-issues progress, Priority, Start date, Target date, Size, Component and Disposition.

The ticket window shows these in a fixed order: Status, Size, Type, Priority, Component, Disposition, Milestone, Assignees, then the rest.

The project's Status values are `S0: To Do`, `S1: In Analysis`, `S3: Ready For Implementation`, `S4: In Implementation` and `S5: Done`.

## Issue types

The organisation has nine issue types, which the tiers use in full: Task (a specific piece of work), Bug, Feature, Question (investigation), Epic, Maintenance, Documentation, Incident (something wrong found outside the current change) and Test.

## What is missing

**Open.** For the new flows the layer needs:

- Create an issue with a **type**, a **milestone** and project fields (Priority, Size, Status).
- Read a ticket's **parent**, its **sub-issues** and its **blocked-by** links, to check that a unit's parent, when it has one, is an M or an Epic or L grouping, and to order units. An Epic or L parent is only a grouping; the unit is its own delivery. githubkit 0.17.1 has `get_parent`, `list_sub_issues`, `add_sub_issue` and `add_blocked_by_dependency`.
- **Search** open tickets, to find earlier logic to build on and to dedupe backlog follow-ups.
- **Apply an analysis** to a ticket: edit the body sections and attach the logic file, then refetch. **Agreed.** The logic file and the plan are issue artifacts (`github.artifact`), not uploads: the old `gh-attach` extension needed a signed-in browser session, and GitHub has no upload API. Artifacts are in public preview and may change.

The `Ticket` model has no parent, children or milestone yet.

## Unverified

- Writes against the real GitHub were tested only through a local stub. Reads and the project status moves were tested against the real one.
- The real response shape of creating a label.
- Projects owned by a user and not an organisation.
- Fetching over an SSH remote. Fetching over HTTPS uses the token.
- Where `GITHUB_TOKEN` is exported in the developer's shell. It was found to have no `project` scope while the saved `gh` login did, and the source of the variable was not found.

## The reviewer app

**Built.** Reviews are posted as the app `fugue-reviewer`, which is already registered and installed. Its record (`~/.config/fugue/reviewer-app.json`, setting `github.reviewer_app`) holds the app id, the installation id and the path of the private key, which stays on the machine and is read only to sign in. With no record, reviews come from the token's own account.

- **Tried against GitHub.** The app submits a review with inline comments (it asked for changes and then approved), posts plain comments, lists the conversations and replies in them. A conversation has two sides: the reviewer is the app and the implementation is the account of the token, so the two can be told apart.
- **A finding.** The app cannot resolve a conversation: GitHub answers "Resource not accessible by integration" with its present permissions (pull requests: write, contents: read). The account's own token can, so resolving uses the token. **Open.** Whether to give the app more permission so the reviewer's resolving shows as the app, which would probably mean contents: write, and so the right to push.
