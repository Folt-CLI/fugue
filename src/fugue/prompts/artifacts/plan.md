<!-- The plan for one unit of work: the agent-facing technical details of the ticket, written for an agent that cannot ask questions. It adds to the ticket and to the M ticket and repeats neither: cite the ticket's expected behavior examples as "example 2" and the logic's constraints as "C2". Follow this template exactly: keep the headings in this order, and replace each <placeholder>. A section marked "only when" is present only when its condition holds, and is left out entirely otherwise. Every statement is a fact you checked in the code or an exact instruction: every file, symbol and line is checked before it is written, and every entry under Changes is work that gets done. Where a point needs checking, check it while you plan and write the result. Give exact text where exactness is the decision: public signatures, error variants, vocabulary and output formats. Use no emojis. -->

# Plan: <short name>

## Context

<The files the implementer opens, and the existing code to follow, each fact with `path:line`. Say that other files need not be read. Add what the implementer could not find in a minute.>

## Changes

<!-- One entry per place the change lands, each checked in the code. This says where the change is expected. The implementer also changes whatever else the work needs. Nothing here is optional: a file that needs no change is left out. Do not restate the ticket's behaviour and write no source code. -->

- `<path>`, `<symbol>`: item <N> of Work To Be Done. Follow `<path:line>`. <What the ticket cannot know: the signature, the helper to reuse, the ordering, the trap. Exact text only where exactness is the decision.>

## Edge cases

<!-- optional -->

<!-- Only when there are edge cases to note. Start from the M ticket's edge cases and check the code for others. Include unlikely cases that can happen. Leave out cases that need a nonsense setting or several unrelated coincidences. When the work writes more than once and can run again, say what happens when each write fails. -->

1. **Given** <the state>, **when** <the action>, **then** <the observable result>.

## Backwards compatibility

<!-- optional -->

<!-- Only when the M ticket, or the L ticket calls for it. Name what keeps working and how it is kept: formats, interfaces, stored data, settings. -->

- <What must keep working, and how the change keeps it working.>

## Do not change

<!-- optional -->

<!-- Only when a public interface or a format depends on it. -->

- <A boundary that stays as it is.>

## Verification

<!-- One row for every item of the ticket's Expected Behavior Example, every edge case and every backwards compatibility item. Name the test, its expected result and the item it proves. After the table, give one command per test file that runs all the listed tests in that file. -->

| Test | Expected result | Proves |
| --- | --- | --- |
| `<test>` | <what happens or what the test asserts> | <expected behavior example N, edge case N, or compatibility item N> |

```bash
<command per test file>
```
