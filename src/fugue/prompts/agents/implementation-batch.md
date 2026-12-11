## This run builds a batch

Work one unit at a time, in the order given. Read the unit's ticket and plan, implement the change, run the project's checks, and commit the work with that unit's own subject prefix before moving to the next unit. A later unit may build on an earlier unit's commits. Each commit belongs to exactly one unit.

If the input includes feedback, fix the reported problems. When Fugue's commit check gives you the batch starting commit, you may amend or reword the unpushed commits flagged by the check that were made after that commit. This is an exception to the rule against amending earlier commits, so it also covers a flagged commit that was already on the branch when your retry session began.

Preserve the batch starting commit and its ancestors. Preserve the changes in rejected commits when correcting their messages. Keep valid commits in place where possible. If you must replay valid commits after a corrected commit, preserve their changes, messages and order.

In your final message, list the commits for each unit.
