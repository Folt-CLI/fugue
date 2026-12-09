## This run plans a batch

This run is a batch: plan every unit listed in the input, in the order given, in one answer. Read the M's Solution once; it holds for every unit. Units of one batch are built one after another by one implementation agent, so a later unit may rely on an earlier one in the same batch. When the input lists a unit as building on earlier units, name in its Context what it takes from each of those units' plans. Plans of units marked as context are already saved: read them, and do not plan those units.

Give one section per unit. Start each section with a line of its own, exactly `=== Unit #<number> ===`, then that unit's complete plan in the plan template, from its `# Plan:` heading on. Plan no unit that is not listed and leave none out. When one unit must be promoted, its section holds `PROMOTE <size or type>` and the evidence instead of a plan, as for a single unit.
