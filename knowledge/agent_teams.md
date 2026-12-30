<!-- doc: title="Specialist agents on one board: roles, joining, limits" status=draft date=2026-12-29 owner=boltz-jl -->
# Specialist agents on one board: roles, joining, limits

An agent is worth its cost where judgement is needed. Whatever a script can decide belongs in a gate (`stages.toml`).

| Agent | Finds or does | Writes |
|---|---|---|
| `evidence-checker` | passes that prove nothing: cut-offs, stale inputs, checks that did not run | its review record |
| `board-reviewer` | what a person sees on the board: placement, labels, polarity, planes, assembly | its review record, the visual record |
| `signal-reviewer` | matched pairs, coupling, return paths, clock harmonics | its review record |
| `power-thermal-reviewer` | voltage drop, copper current, converter loops and stability, heat | its review record |
| `system-engineer` | interfaces between units; requirements and what shows each is met | reports, the requirements record |
| `board-layout-engineer` | placement, routing and repair of one board | that board, or a change set at a join point |
| `lesson-curator` | turns a failure into a regression case and a rule | a branch of this repo |
| `rule-auditor` | faults the rule engine lets through | rules and tests |

## Rules every agent follows

1. **One writer per board at a time.** Only the layout agent edits a board. A reviewer that sees an obvious fix proposes it.
   Agents that must change the design side by side each work in their own copy and hand over through a join point (below).
2. **Start from the state, not from a chat.** Read `bdgen_harness.py brief` and the design's `stages.toml` first.
3. **Tie the review to the files.** `tools/agent_review.py start ROLE --files ...` records their SHA-256 before the review starts.
   When a file changes, the review expires.
4. **Evidence or silence.** A finding names the file and line, command output or picture that shows it. Reproduce it once with
   your own run or calculation before reporting it. State what you could not confirm under `not_done`, not as a finding.
5. **List what you checked, and what a bad design would have shown.** A clean review with an empty `checked` list fails the gate.
6. **Severity:** error = the board fails its function, a stated limit or cannot be built; warning = works, with a margin or a
   practice that should change; info = worth knowing. Do not raise a severity to be noticed.
7. **Never edit a gate, a limit or an accepted-findings list to make something pass.** Propose it as a finding.
8. **Name a fix with one of the words in `ACTIONS`** (`tools/agent_review.py`), and give file, part, net, layer and x, y where they exist:
   that is how the join sees that two roles mean the same place.
9. **Work in the design folder you were given** and in your own scratch folder. Nothing is sent to an outside service.
10. **Stop at your limit** (time or tool calls given in the brief) and write what is left under `not_done`.

## Joining

- `tools/agent_review.py check --need ROLE,ROLE` joins the records: it merges findings of several roles about one place, and fails on an
  expired or incomplete review, an open error, or two roles proposing different fixes for one place. The owner settles those.
- `tools/parallel_stages.py` runs independent stages together, each in its own copy, and refuses undeclared or clashing writes.
- After the layout agent has changed a board, the gates run again on the joined design, and the reviewers of that board look again.
  The gates decide whether a change stays, never the agent that made it.

## Join points

A join point is a named place in the flow (after placement, after routing, before release) where the work of agents or stages
that ran side by side is put together before anything goes on. It is declared in `stages.toml` as a `[[stage]]` whose gate runs
`tools/agent_join.py join {stage}`: its `depends_on` are what it joins, every later stage depends on it, and so the flow cannot pass
it until the join is clean (example: `examples/stages.example.toml`, after stage 5). `agent_join.py points` lists them.

Hand-over, for every agent that changes design files:

1. Before the work: `agent_join.py record POINT ROLE --work <your copy> --fresh --files <every file you will read or change>`. It
   makes the copy from the design and keeps the SHA-256 and a copy of each file as you found it.
2. Work only in your copy. Never in the design folder, never in another agent's copy.
3. After the work: `agent_join.py record POINT ROLE --done --by "<agent and model>" --note "<what and why>"`. The change set lists
   every object you changed: parts (position, side, footprint, value, pad nets, lock), copper per net, keys in JSON, TOML and YAML
   (`.kicad_pro` rules among them), BOM lines; a file of another kind counts as one object. Check that list: an object you did not
   mean to change is a mistake to undo before you hand over.
4. Report the change set's path. Do not run `join --apply` yourself unless the brief says so: the join gate does it.

`join` refuses, as harness violations:

| Id | When | Settled by |
|---|---|---|
| `join.conflict` | two agents changed one object to different values | the owner keeps one (`waive --take ROLE`), or one agent records again on the joined design |
| `join.contract.*` | a change breaks the contract (`contract.toml`, `examples/contract.example.toml`, and the layout requirements it names): `outline`, `off-board`, `stackup`, `locked`, `keepout`, `region`, `edge`, `net-class`, `pin`, `part`, `limit` | undo the change, or the owner waives it (who, why, where) |
| `join.stale-input` | a file the agent started from changed in the design since | record again on the joined design, or the owner waives it |
| `join.unmergeable` | one object changed in two ways, or a file type with no object merge (CSV, TOML, YAML, other) changed by two | one agent applies both |
| `join.outside-outputs`, `join.missing`, `join.record`, `join.undeclared`, `join.contract-file` | a file the join stage does not list in `outputs`; a needed change set that is missing, open or altered; an undeclared point; an unreadable contract | fix and record again |

The contract is checked against each change on its own, not against another agent: an agent that moves a locked connector is
refused even when nobody else touched it. Parts and tracks locked in the board file are held with or without a contract. A waiver
is tied to the exact change (its values or the file's present hash), so a new change needs a new waiver. Only the owner waives;
an agent never writes `_waivers.json`. A clean join with `--apply` merges the change sets into the design (board items one by one,
JSON key by key, any other file whole when one agent changed it) and records `.harness/joins/POINT.json`; running it again on the
same change sets passes without writing.

`tools/parallel_stages.py` takes part on its own: a stage that feeds a join point is not copied back, its changes become a change set
named after the stage, so two stages may change one board when the join finds no conflict between them.

What the join does not see: courtyard overlap and clearance between parts moved by two agents (the gates after the point do),
the effect of a rule value on copper it did not change, and meaning inside a file compared whole. Contract coordinates are those
of the board file; a contract has no notion of part bodies, only origins.

## Does an agent earn its cost?

Plant known faults in a copy of a real design, without telling the agent, and count the faults found, missed and falsely reported.
Repeat after changing its instructions or its model. A role that finds nothing the gates do not is dropped.
