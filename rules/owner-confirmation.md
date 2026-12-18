# Owner confirmation

## Ask before mutation

When a check needs a plain go/no-go or a choice in words, send a named question
to the owner in chat, or send it to the owning orchestrator to relay. A command
emits `OWNER_QUESTION` followed by JSON instead of reading stdin. For an existing
readiness refusal or skill instruction without that output, assemble the same
fields before asking:

- `name`: the decision, such as `apply-deferred-groups` or `clear-cell-hold`.
- `question` and `choices`: the plain-language question and available answers.
- `changes`, `deferred`, `undo_first`: exact scope, groups left unplanned, and
  anything that must be erased before applying. Say “Nothing” where appropriate.
- `proceed`: the exact command/flag for the selected action, with world, cell,
  feature and paths filled in. If an input is missing, ask for it first.

Keep the current build intact while waiting. Inspect readiness and deferred
groups before an undo; feature reapply and layer redo preflight this themselves.
A custom undo/apply sequence must do the same check before its first undo.

The orchestrator asks the owner and waits for the actual answer. After a real
yes, it can run the confirming command or tell the builder to run it. The relay
names the question, scope, owner's answer and permitted command; the builder
accepts that explicit relay as the owner's consent. Reuse consent only for that
action and unchanged scope. Existing explicit authorization in the conversation
can be relayed without asking again. A builder never answers for the owner and
never sets `UNATTENDED` to escape a question. Only an owner-authorized unattended
run lets the orchestrator set it; its existing behavior and safety limits remain.
No answer means keep the action pending and report the named question.

Deferred apply offers a command-local `AI_WORLDBUILDER_CONFIRMED_DEFERRED_PLAN`
environment setting for the exact builder invocation. The wrappers
`reapply_feature.py --confirm-deferred` and `redo_layer.py --confirm-deferred`
transport that consent only to the intended apply process. These are records of
an owner's yes, never substitutes for asking.

For a run of applies in one cell, the owner can approve that cell's deferred groups once:
`python3 scripts/cell_registry.py --world <world> approve-deferred <tx,tz>`. It lists the groups
and reads the answer from an interactive terminal only (it refuses without a TTY; this is a
convenience check, not protection, so an agent must never run it or write the record itself). The record is a line in `registry/deferred-approvals.jsonl`
keyed by cell and a digest of that cell's group refs. The gate accepts an apply when every
deferred cell it touches has a matching record. Any change to a cell's deferred groups stops
the record matching, and the prompt returns. Other gates are unchanged: the environment
setting, `--confirm-deferred` and unattended runs behave as before.

## Owner-only decisions and safety gates

When the owner must look and judge, present the picture/in-world result or place
and wait for their verdict. This includes snag/fix review, screenshot comparisons,
entrance/terrain checks, naming a place and pinning the home point. An orchestrator
can arrange or relay that review; its own opinion cannot confirm it.

Licence, cost, purchase, deletion, logout, lock and external-destination
gates keep their existing consent requirements and technical checks. Downloads
need no owner permission: the agent passes any size flag itself and the plan is
logged. A yes to
deferred groups authorizes none of those. A fresh lock stays protected, and a
hold can be cleared only with the agreement required by that hold.

The [confirmation inventory](../docs/agents/owner-confirmation-inventory.md)
classifies the current command and skill checks; follow this protocol for future
plain-word questions too.
