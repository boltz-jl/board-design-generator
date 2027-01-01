<!-- doc: title="Using board-design-generator from a design repo, and where to change it" status=current date=2026-12-30 owner=boltz-jl -->
# Using board-design-generator from a design repo, and where to change it

For people and AI agents working in a project that includes board-design-generator (usually as the submodule `bdgen/`). Setup, the
design repo layout and the skills plugin are in [FRAMEWORK.md](FRAMEWORK.md); this page is what a session needs.
Copy the snippet at the end into the design repo's `AGENTS.md` so every session there finds it.

## 1. Which board-design-generator you have

```
git -C bdgen remote get-url origin
```

- **This repo** (the public core): changes come here by PR.
- **A private layer**: a fork of this core that adds a project's own rules and records. You can tell by the file
  `bdgen/.harness/layer.toml`. Its `bdgen/AGENTS.md` says where changes go and takes precedence over this page.
  As a rule a layer sends generic changes to the core first and keeps only its own files.

## 2. Start of a session

1. `python bdgen/tools/bdgen_harness.py brief --design <board dir>`: stage reached, failing gates and their top
   findings, open questions, last decisions. Read it before anything else; it replaces the chat history.
2. `python bdgen/tools/stage_gate.py status --design <board dir>`: the stage table (FRAMEWORK.md, "Stages and gates").
3. `python bdgen/tools/pin_status.py`: how far your pin is behind board-design-generator's main, and the newer `CHANGES.md` entries
   that say `Affects units: yes`. Read those; move the pin by PR (section 3). Section 5 runs this at every session start.
4. Use the skill for the task (plugin `bdgen`, or read `bdgen/.claude/skills/<name>/SKILL.md`):

| Task | Skill |
|---|---|
| Where the board is, moving it through a gate, resume and repair | `stage-gates` |
| A new part or real pins for a placeholder | `part-intake`, `datasheet-source` |
| Checking a design (rules, ERC, DRC, spec, pin data) | `design-check` |
| A schematic that reads as hand-drawn | `schematic-drawing` |
| Board file, placement and routing | `pcb-emit`, `placement-practice`, `pcb-place-route`, `board-layout` |
| Analyses after layout | `post-layout-analysis` |
| Ordering the board | `fab-release` |
| A decision that others will build on | `decision-record` |

Before routing a placement, `python -m bdgen.cli routability <board>.kicad_pcb --png heat.png` names the BGA
sides that cannot escape, the congested regions and the via-starved ones (`pcb-place-route` skill).

Record decisions and questions as you go (`bdgen_harness.py note decision "..." --why "..."`); the next session
reads them in the brief. When a gate fails with mechanical fixes registered, `bdgen_harness.py repair <stage>` applies
them within a budget and writes `.harness/blocker.md` when it stops short; fixes that are not yet trusted are
written as proposals there, applied only by `bdgen_harness.py fixers approve <id>` (FRAMEWORK.md "Mechanical fixes").

## 3. Rules while using it

- **Never edit `bdgen/` inside the design repo.** The submodule is a pinned copy: edits there are not reviewed, are
  lost at the next pin bump and change every board that shares the checkout. Change board-design-generator in its own repo (below).
- **Design data stays in the design repo**: parts chosen, nets, floorplan, results, decisions, reviews.
- **Move the pin on purpose**: `git -C bdgen pull`, run the design's checks, commit the new pointer by PR.
- A finding about board-design-generator that you cannot fix now: an open item in the repo your submodule points at.

## 4. Where to make a change

| You found or want | Where it goes |
|---|---|
| A bug in a board-design-generator tool, a missing check, a better default | board-design-generator, by PR, with a regression case in `regress/cases/` where a script can show it |
| A lesson that holds for any board | board-design-generator `knowledge/<topic>.md`, stated generically (`knowledge/README.md`), and the skill for that task in the same PR |
| A lesson that only makes sense with your design's names or numbers | your design repo (or your project's lessons home), never board-design-generator |
| Your design's parts, nets, layout, analyses, decisions | your design repo |
| A part with public datasheet data | board-design-generator part library, with the source cited (`part-intake`) |
| A part under NDA or a confidential pin map | your design repo |

"board-design-generator" means the repo your submodule points at. If that is a private layer, follow its `AGENTS.md`: generic
changes usually go to this core first, then reach the layer when it syncs, then your design at its next pin bump.
Nothing project-specific comes to this core: no project, unit, board, net or person names, issue keys or internal
links. Write the generic form ("on a 0.8 mm BGA ..."), as FRAMEWORK.md, "The boundary", shows.

## 5. Staying current, and sending lessons back under review

**Know at every session start how old your pin is.** A session-start hook in the design repo's
`.claude/settings.json` (Claude Code) runs the check and puts its output in front of the session:

```json
{
  "hooks": {
    "SessionStart": [
      { "matcher": "startup",
        "hooks": [ { "type": "command", "timeout": 60,
                     "command": "python3 bdgen/tools/pin_status.py 2>/dev/null || python bdgen/tools/pin_status.py" } ] }
    ]
  }
}
```

It only reports; it never moves the pin. Other agents: run the same command first (put it in your `AGENTS.md`).

**Get the pin bumps proposed for you.** Dependabot opens a pull request when the submodule's remote moves, without
GitHub Actions. In the design repo, `.github/dependabot.yml`:

```yaml
version: 2
updates:
  - package-ecosystem: gitsubmodule
    directory: /
    schedule: { interval: weekly, day: monday }
    allow: [ { dependency-name: bdgen } ]
    commit-message: { prefix: "bdgen pin" }
```

A private submodule needs the organisation to let Dependabot read it (organisation settings, Dependabot, grant
access to private repositories). The pull request is then reviewed like any other: read the entries `pin_status.py`
lists, run the design's checks, apply what an `Affects units: yes` entry asks for in the same PR.

**Send lessons and fixes back, with the repository as the gate.** A session writes the change on a branch of board-design-generator's
repo and opens a pull request (section 4 says what goes where). For review to be a real gate:

- Agents push and open pull requests under **their own account** (a machine user or a GitHub App), not a
  maintainer's: GitHub never counts an author's approval of their own pull request.
- `main` is protected: pull request required, one approving review from a code owner (`.github/CODEOWNERS`),
  stale approvals dismissed on new commits, the required CI checks passing, and the rules applied to
  administrators as well.
- Agents never merge their own pull requests; a maintainer approves and merges.

## Snippet for the design repo's AGENTS.md

```
### board-design-generator (board-design framework, submodule bdgen/)
- Read bdgen/USING.md first; start each session with
  `python bdgen/tools/bdgen_harness.py brief --design <board dir>`.
- Never edit bdgen/ here. Tool fixes, generic lessons and skills: bdgen/USING.md section 4 (and bdgen/AGENTS.md
  if board-design-generator is a private layer). Design data and design-specific lessons stay in this repo.
- `python bdgen/tools/pin_status.py` at the start (a session-start hook runs it: bdgen/USING.md section 5); bump
  the board-design-generator pin by PR after reading board-design-generator CHANGES entries marked "Affects units: yes".
```
