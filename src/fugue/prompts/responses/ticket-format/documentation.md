<!-- Ticket body for a Documentation, as it is created. A Documentation is a unit of work with an M ticket above it: one cohesive objective, with the supporting changes it needs. It follows the implementation unit specification. The ticket is the readable contract: a reviewer can tell what changes, where it belongs, what it does and which rules it obeys without opening the code. The exact locations, identifiers and commands are in the plan, which is attached to the ticket as `plan.md`, and its link goes under Details. Follow this template and keep its headings in this order. Remove a section that does not apply and never write "Not applicable". Describe components and behaviour in the project's own words, with exact names only where they are public: a command, a configuration key, a user-visible error. Describe only what changes and what must stay. Keep paragraphs to three lines or fewer. Use short bullets, bold labels and tables. Use no emojis. -->

## Summary

<The exact work, in one or two sentences. The change to the code, not the feature around it.>

<!-- Keep this block quick to read: one line of one sentence for each label. Existing behavior is what it does today and is left out when the unit creates something new. New behavior is what the user sees afterwards, and is left out when it would only repeat the sentence above. Who benefits is "who, because why": the reader of the document. Impact on existing use says what changes for current users, and says "None" when nothing does. -->

- **Existing behavior:** <What it does today.>
- **New behavior:** <What it does after this unit.>
- **Who benefits:** <Who, because why.>
- **Impact on existing use:** <What changes for current users, or None.>

## Agreed in #<M>

<!-- The constraints of the M ticket that this unit carries out, by id, each with a short line saying what it means for this unit. Cite the id and do not copy the constraint's text. -->

- C<N>: <What it means for this unit.>

## Target

- **Action:** <Create, Modify, Remove, Move, Replace or Extract>
- **Type:** <The kind of component>
- **Location:** <The subsystem or layer, when it helps>

## Work To Be Done

<!-- For documentation, say which document changes, which statements are added, changed or removed, and who reads it. Use the sections that fit the target: for a class its responsibility, properties, behaviours and invariants; for an operation its inputs, behaviour, rules, outcome and failures; for a command its arguments, behaviour, output and exit conditions; for configuration its values, defaults and validation. For an existing component, list only what is added, changed or removed. Add a "Supporting changes" list for the other components the objective needs. Number every item (1, 2, 3, ...) in one running sequence, so the plan and the review can cite "item 2". -->

## Expected Behavior Example

<!-- Number every item, so the plan and the review can cite "example 2". The outcomes, the failures and the existing behaviour that must stay. Leave this section out when the changes verify themselves. -->

1. <An outcome that can be observed when the work is done.>

## Details

<!-- Leave this section empty when the ticket is created. Fugue writes the link to the attached plan here, such as https://github.com/<owner>/<repo>/issues/<N>/artifacts/<number>, when the plan is written. -->
