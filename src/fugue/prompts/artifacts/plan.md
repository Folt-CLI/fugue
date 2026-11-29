<!-- The plan for one unit of work: the agent-facing technical details of the ticket, written for an agent that cannot ask questions. It adds to the ticket and to the logic and repeats neither: cite the ticket's verification as "ticket verification 2" and the logic's constraints as "C2". Follow this template exactly: keep the headings in this order, and replace each <placeholder>. A section marked "only when" is present only when its condition holds, and is left out entirely otherwise. Every statement is a fact you checked in the code or an exact instruction: every file, symbol and line is checked before it is written, and every entry under Changes is work that gets done. Where a point needs checking, check it while you plan and write the result. Give exact text where exactness is the decision: public signatures, error variants, vocabulary and output formats. Use no emojis. -->

# Plan: <short name>

## Component

<The one component this unit changes, named exactly as the list in your instructions gives it. A unit has one.>

## Context

<Where the change lives and how the project already does this kind of thing: the files and symbols involved and the existing code to follow, each fact with `path:line`. Add what the implementer could not find in a minute.>

## Changes

<!-- This says where the change is expected. The implementer also changes whatever else the work needs. -->

- `<path>`: <the behaviour this file changes to, in one line, with the symbol.>

## Edge cases

<!-- optional -->

<!-- Only when there are edge cases to note. They come from the logic's edge cases and from reading the code: empty or missing input, restarts, repeated runs, concurrency, boundaries, failures half way. -->

1. **Given** <the state>, **when** <the action>, **then** <the observable result>.

## Backwards compatibility

<!-- optional -->

<!-- Only when the M ticket, the L ticket or their logic calls for it. Name what keeps working and how it is kept: formats, interfaces, stored data, settings. -->

- <What must keep working, and how the change keeps it working.>

## Do not change

<!-- optional -->

<!-- Only when a public interface or a format depends on it. -->

- <A boundary that stays as it is.>

## Verification

<!-- One row for every item of the ticket's Verification, every edge case and every backwards compatibility item, each named in the last column. -->

| Command | Expected output | Proves |
| --- | --- | --- |
| `<command>` | <what it prints or returns> | <ticket verification N, edge case N, or compatibility item N> |
