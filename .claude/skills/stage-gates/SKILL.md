---
name: stage-gates
description: Find out which stage a board has really reached, and move it to the next one through its gate. Use at the start of work on a design, before claiming a stage is done, after any late change (part swap, footprint fix, schematic edit on a routed board), and before a release or an order to a manufacturer.
---

# Stage gates

The framework's stages (FRAMEWORK.md "Stages and gates"): requirements, part selection, part intake,
schematic, analysis, placement, routing, post-layout simulation, release, bring-up. A design lists how each
stage is checked in `stages.toml`; `tools/stage_gate.py` runs them in order.

## Every time

1. `python <bdgen>/tools/stage_gate.py status --design . --quick` and read the table. The board's stage is the
   last stage passed with every stage before it passed. Work on the first stage that fails, not a later one.
2. Before saying a stage is done, run its gate: `stage_gate.py run <stage> --design .` (without --quick).
   Report the result as the tool printed it.
3. After a late change, find the earliest stage the change touches and re-run from there:
   - part number, grade or package changed: part selection (1)
   - footprint, pin table or symbol changed: part intake (2)
   - schematic or value changed: schematic (3), analysis (4) if it affects a budget or threshold
   - anything moved or re-routed on the board: placement (5) or routing (6), then post-layout (7)
4. Before release (8), run `status --all` without --quick and keep the `--md` page with the fab package.

## Resume and repair (harness runtime, FRAMEWORK.md "The harness runtime")

- At the start of a session on a design, read `python <bdgen>/tools/bdgen_harness.py brief --design .` before
  anything else: stage reached, failing gates with their top violations, open questions, last decisions. It
  replaces re-reading the chat. `run --all --resume` re-runs only stages whose inputs or gates changed.
- Record a choice when you make it: `bdgen_harness.py note decision "..." --stage <s> --rejected "..." --why "..."`;
  a question for the owner: `note question "..." --stage <s> --owner <who>`.
- On a failing stage whose violations carry mechanical fixes (route style counts, plane pads left open, unfilled
  zones, dangling copper, a via too close, overlapping courtyards), `bdgen_harness.py repair <stage> --dry-run` shows
  what it would apply; without --dry-run it runs them through the design's `bdgen-fix` `[[fixer]]` and re-runs. Each
  run is on a copy and is refused if it touches locked copper or a locked part, goes outside the fixer's scope, or
  raises any DRC count (FRAMEWORK.md "Mechanical fixes"). When it stops without green, read `.harness/blocker.md`
  and finish by hand. It never loosens a gate.
- Fixers below the auto threshold only propose. For each proposal in the blocker, read
  `.harness/proposals/<id>/summary.md` (counts before and after, every item changed) and open `after/` in KiCad;
  then `bdgen_harness.py fixers approve <id>` or `fixers reject <id> --why "..."`. Always give the reason: rejections
  are the evidence that keeps a fixer from auto mode. Approve only what you looked at; a proposal is stale once the
  board changed, so re-run repair rather than approving an old one.
- Never raise a fixer's confidence by hand. `harness_fixers.py promote <design dirs>` says when one has earned auto
  mode (5 clean outcomes on 3 boards since its last rollback or rejection); the change goes to board-design-generator by PR. A design
  may demote a fixer in `.harness/fixers.toml` (`mode = "propose"` or `"off"`).

## Rules

- A gate is a command that exits 0, or a signoff file that says so. Not a sentence in a chat.
- Never loosen a gate to pass it (a threshold raised, an allow-list entry without a datasheet citation, a
  check marked heavy to skip it). Fix the board, or record a waiver in the design's deviations register and
  make the gate read that register.
- A stage with no gate does not pass. If a design has no check for a stage, write one (often a small script
  or a signoff file with a status line) before moving on.
- Heavy gates (KiCad DRC, simulations) run one KiCad process at a time and inside the machine's memory cap.
