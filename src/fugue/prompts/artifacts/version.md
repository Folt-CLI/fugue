<!-- One version of the logic of an M ticket, attached to the ticket as `logic_<n>.md`. It is complete: the developer reads it and compares it with the other versions without reading anything else, and the version they accept becomes the ticket's Solution. Make flows and diagrams the centre of it. Follow this template exactly: keep every heading, in this order, and replace each <placeholder>. Write Mermaid diagrams in fenced blocks, with only `flowchart TD`, `stateDiagram-v2` and `sequenceDiagram`. Keep paragraphs to three lines or fewer. Use short bullets, bold labels and tables. Use no emojis. -->

# Logic <n>: <name>

<One or two sentences: the idea of this version, and how it differs from the others.>

## Flow

```mermaid
flowchart TD
    A[<start>] --> B{<decision>}
    B -- <yes> --> C[<step>]
    B -- <no> --> D[<step>]
```

<!-- Add a state diagram when the thing has states, and a sequence diagram when several parties talk. -->

## Rules

| Rule | Detail |
| --- | --- |
| <The situation.> | <What happens.> |

## Edge and failure cases

| Case | Behaviour |
| --- | --- |
| <The situation.> | <What happens.> |

## Constraints

1. <A constraint, which later work cites by its number.>

## Cost

- <About N units of work, and what they are.>
- <Tokens or running time, and the choice it leaves the developer.>
