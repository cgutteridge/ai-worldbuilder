# Tool design principles

Read when drafting or reviewing a tool task, a spec generator or a planner change.

## The tool serves any place, not this cell

- The tool must handle any place in the UK as a minimum, with hints for common things (roads,
  homes, industrial, park, rural, commercial). Put effort into generic solutions even if each case
  is less perfect: districts beyond residential will be needed, and houses-only or
  Southampton-only engines would be duplicated later.
- Key behaviour by land-use class with a default for unknown; make residential the first instance;
  test with synthetic inputs, not one cell's data. Keep the evidence ladder (observed, then street
  or area evidence, then labelled inference); an unknown class never invents fences.
  Street furniture requires an observed mapped point, imagery or street-view read;
  labelled inference, road lighting tags and area conventions never authorize furniture.
- Other people install their own lidar, aerial, vector map and street imagery providers. Never
  assume one country's lidar programme or any named vendor in tool code, tasks or plans. Phrase work by
  reference type (lidar, aerial, vector map). Height data goes through
  `lib/sources/lidar_provider.py` or a catalogue row, not a shim naming a vendor
  ([provider name audit](../provider-name-audit.md)).

## Snags are fixed in the tool that made the spec

- When the owner reports snags on a built building, name the tool step that produced the wrong
  thing and file or extend a tool task. Do not hand-edit that building's world spec (colour,
  material, storeys, windows) unless the owner asks for a spot fix. The rebuild waits on the tool
  tasks and regenerates specs with the tools. Check the tracker for a task another session just
  filed for the same snag.
- When one unit looks wrong because it is physically joined to its neighbours, improve how the
  tool plans runs of buildings; do not rebuild that parade shop by shop. Test the planner end to
  end on a fresh run (dry run, then the owner looks in game) before adding more evidence or repair
  slices. A slice with no consumer is a smell.
- A touching run of non-house buildings is better planned as one combined multi-way spec
  (`typology_spec.py --ways ...`, per-building reads stay cached). Evidence (Papa John's run, 11
  shops, 2026-12-05): 158 glass blocks landed on party walls when planned singly, 13 when planned
  together; the owner judged the result "great". A single row-level designer read cut tokens about
  4.7x but agreed with per-building reads on only 74% of fields, so reads stay per building.
  Combined planning is not yet the default.

## Built work stands until the owner or sherlock says otherwise

No tool change, check or later build may mark a built ground, trees, decor or labels layer as
not done or queue it for redo. Say what changed as a warning on a finished layer. A rebuild
happens only when the owner agrees or a sherlock review decides it is needed
([ADR 011](../adr/011-built-layers-stay-done.md)).

## Scope: nothing the player cannot see or use

Do not build underground things not relevant to humans or cars. Culverts, waterway tunnels and
similar buried water carriers are out of scope: no live writes, no review, no tool tasks for their
refusals. Tunnel trials and the portal-ramp work cover road, footway and cycle passages only
([bridges and tunnels](../plans/bridges-and-tunnels.md)).
