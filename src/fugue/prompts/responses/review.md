<!-- What the reviewer ends with, after it has posted its blocking findings on the pull request with its tools. Follow this template exactly: keep every heading, in this order. The blocking findings are not repeated in full: they are already on the pull request. Non-blocking findings are written only here and are never posted. Each one stands alone, because it will be filed as a ticket and worked much later by someone who has not seen this review. Use no emojis. -->

## Blocking

<One line for each blocking finding that is open on the pull request (new or from an earlier round), with its file and line, or "None.">

## Needs a decision

<!-- optional -->

**Question:** <one line>

**Choices:**
1. <choice>
2. <choice>

**Recommended:** <number of a choice> - <one sentence of reason>

**Constraint:** C<number> or none

## Non-blocking

<!-- optional -->

- **Nit** (#<unit>) `<path>:<line>`: <what is wrong, the current text and the exact new text.>
- **Gap** (#<unit>) `<path>:<line>`: <which case, what happens now, what should happen, and one or two example fixes.>

## Outside the change

<!-- optional -->

- `<path>:<line>`: <a finding about code this change did not touch, with what is wrong.>
