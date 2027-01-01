---
name: fab-release
description: Take a finished board to an order with a board house (PCBWay, JLCPCB or another fab and assembler) - readiness checks, the requirements check, the file set in the vendor's format, what the quote must confirm. Use when a board is about to be ordered, when asked whether files are ready to send, and when choosing between board houses. For a turnkey design-and-assembly contract use knowledge/vendor_package.md instead.
---

# Releasing a board to a board house

Stage 8 for a direct order: you send the files, and the board house builds them and assembles if asked. A board
that passes DRC and `verify_board` can still be unorderable. On a private prototype (2026-12) that passed both, a
readiness check found:

- no fiducials, with eight fine-pitch parts on the top;
- 44 parts without an orderable part number;
- one relaxed rule the fab had never been asked to confirm;
- no Gerbers or drill files.

## 1. Before generating anything

- **Stages 2-7 pass on the final board:** `stage_gate.py status --all`. The routing gates come from the
  `board-layout` skill, and the analyses that apply from the `post-layout-analysis` skill.
- **Vendor and options**, chosen against the board's needs:
  - layer count and stack-up (a dielectric the design depends on, for example a thin first dielectric under a
    power loop);
  - finish (ENIG for fine-pitch, bare die and flat pads);
  - copper weight;
  - via-in-pad filled and capped;
  - smallest drill against board thickness (aspect ratio);
  - electrical test;
  - assembly of special parts. Bare die, 0.4 mm pitch and bottom-terminated parts are beyond some assemblers'
    standard service.

- **Stack-up Dk (measured on a private 14-layer board, 2026-12):** a design stack-up drawn at Dk 3.8 has no
  laminate behind it: JLC's S1000-2M/NP-155F run 4.0-4.4, which put three inner impedance classes 6-12 % low, out
  of ±10 %. Solve the routed widths on the fab's own materials before the order, not after. JLC publishes no
  stack-up over 6 layers; the only 14-layer data is a third-party scrape of its order page whose 14-layer files
  list 10 copper layers. Over 10 layers JLC asks for the stack-up by engineering review: send one, with your
  copper weights and your impedance classes, and ask for their calculated impedance before production.

## 2. Readiness: `tools/fab_ready.py BOARD.kicad_pcb --netlist BOARD.net --fab-rules references/<VENDOR>.kicad_dru`

| Check | Fix when it fails |
|---|---|
| **rules** | Put the rule files beside the board, with silk clearance above 0. Every rule beyond the vendor's file is listed: ask the vendor to confirm each one in writing with the quote. |
| **stackup** | Define the stack-up and finish in the board's setup: the fab notes are written from it. |
| **symmetry** | Mirror layers need the same copper weight and dielectrics. Fix the stack-up, then re-solve impedance on every layer that changed and re-run the SI that depends on it; do not send the fab an unbalanced build. |
| **fiducials** | At least 3 on every side with a fine-pitch part, as parts in the design (so the schematic agrees). Global fiducials go near three corners; add local ones near the finest-pitch parts if the assembler asks. |
| **sides** | Correct the footprint's declared side without moving its pads (set the side, then check every pad's position, layer and net is unchanged). |
| **parts** | An orderable part number on every assembled footprint, in a field the BOM reads. Placeholders such as "CAP" or "RES" fail. For JLC assembly, also their stock code (LCSC field). |
| **netlist** | Values, do-not-populate marks and part numbers must equal the schematic netlist (export it just before: `kicad-cli sch export netlist`). Correct the side that is wrong; `sync_netlist.py` carries the netlist onto the board. Then regenerate the outputs. |
| **visual** | Make the pictures with `tools/visual_check.py plot`, look at every one, and fill in the record beside the board. Fix what you see; only the owner accepts a concern. Any change to the board file needs a new look. |
| **holes** | Copper keep-outs round the mounting holes (`hole_keepout.py`). |
| **soldered hardware** (not in `fab_ready`) | `tools/mount_check.py BOARD --solder "MP*" --expect N` (KiCad's Python): standoffs and nuts that are soldered have a plated hole or a land, a wide enough ring and open mask. Name them in the notes: "plated, do not change to unplated, no paste". |

Then run DRC with parity under the vendor's rule file, and `verify_board`, on the same file.

## 3. Generate: `tools/fab_outputs.py BOARD.kicad_pcb OUT --vendor jlc|pcbway|generic --notes NOTES.md`

- **Files:** Gerbers for every layer, drill files with maps, the zip to upload, the IPC-D-356 netlist, the
  board statistics, the BOM and placement file in the vendor's columns, `FAB_NOTES.md`, and `--step` for the
  mechanical check.
- **The notes file** states what the order form cannot:
  - copper weight;
  - via filling and capping;
  - each relaxed rule and the part it serves;
  - special parts with their stencil (thickness, aperture);
  - test requirements.
- **Check them:** run `fab_ready.py BOARD --netlist BOARD.net --outputs OUT/<board>-<vendor>`. Outputs must be complete and newer
  than the board, with no do-not-populate part on the BOM or the placement list. Open the Gerbers in a viewer (KiCad's GerbView or the vendor's online viewer) and look: an
  outline, layer order, drill hits and paste on the right pads.
- **JLC part matching (measured, 2026-12):** JLC's BOM tool matches on the *Comment* column and the footprint;
  it ignores the MPN column. With the value in Comment, about 20 of 67 lines matched wrongly (01005 parts for
  0402 pads, 21.5k for 1.5k, X7R for a C0G snubber, an aluminium can for a polymer tantalum, 1 % for 0.1 %).
  `fab_outputs.py --vendor jlc` therefore puts the part number in Comment. Review every line of their match
  before you confirm.
- **Vendor-only substitutes:** when a board house stocks an equivalent and not the design part, keep the design
  part in the design and the generic BOM, and pass `--part-map MAP.csv` (Ref, MPN, Manufacturer, LCSC) for that
  vendor's BOM only. The substitutions are listed in that package's `FAB_NOTES.md`.
- **Fiducials per side:** `fab_ready` asks for fiducials only on a side with fine-pitch parts. A bottom with
  passives only passes with none; say so in the notes, as the assembler may still add panel fiducials.
- **Placement rotations:** for JLC, check them in their DFM preview. Their library's zero rotation differs from
  KiCad's for some packages, and a wrong rotation is assembled as drawn.

## 3a. Stock and price: `tools/fab_stock.py OUT/<board>-<vendor>/bom-<vendor>.csv OUT/<board>-<vendor> --boards N`

A board that passes every check can still not be built: a part the assembler has 5 of, a resistor value nobody
stocks, a stock code that points at a different part. Check the BOM against the assembler's library and the
distributors on the day you quote, and keep the result with the package.

- **Sources, in order:** the assembler's parts library (for JLC, the public parts search: by stock code, which
  must be the same part number, else by part number), then DigiKey and Mouser for every line the assembler
  cannot fill (credentials from the environment). Every value carries its source and UTC time.
- **Quantity:** per-board quantity x boards x (1 + attrition), and at least a fixed number extra on passives.
  The assembler adds its own attrition; the check is that the stock covers the order, not the exact count.
- **Buckets:** `jlc_stock`, `global_sourcing` (a distributor has it: the assembler's sourcing service or
  consigned parts), `lead_time`, `no_source`, `not_found` (usually a typo: the part number exists nowhere).
- **FAIL** on not found, a stock code that is a different part, no source, or a lead time past
  `--max-lead-days`, unless `--alternates` lists an approved alternate. **WARN** on thin stock (below 2x need),
  a single stocked source, a lifecycle other than active, and every line the assembler cannot fill itself.
- Distributor prices come in the account's currency (Mouser): totals are kept per currency, never added.
- **Reading a quote from JLC's order form (observed, 2026-12 and 2027-01):**
  - The form moves its rows when an option is chosen (a finish adds a gold-thickness row), so the next click can set
    another option. Look at the page after every choice, and compare all options with the notes before reading the price.
  - The bare-board price shows without an account; the parts step, and so the assembly price, needs a sign-in, which
    is the person's own step.
  - Contacts are not bevelled on boards under 50 x 50 mm: small plug-in cards need a panel with the contacts on its
    outer edge. Design the panel before the quote, as it changes the price.
  - Uploaded files do not follow the design. Write the date and hash of the uploaded zip beside the price, and
    mark the quote out of date when the board changes.
- The snapshot is evidence, not a reservation. Re-run it within a day or two of ordering.
- The assembler's quote page is the only source for bare-board and assembly price. Read it (by hand or in a
  browser) and write what it says, with its date, into a small JSON for the report (`--quote`).

## 3b. Requirements: `tools/fab_requirements.py draft OUT/<board>-<vendor> --board BOARD.kicad_pcb --requirements REQ.md`

The checks above show that the board can be built, not that it is the right board. On a private converter
(2026-12, observed) every one of them passed and the owner had signed, and only then did a pass through the
requirements find a snubber resistor above the derating limit. So go through the requirements before asking anyone
to sign.

- `draft` puts every requirement of the unit into `requirements_check.json` in the package, results blank. Use the
  current requirements: refresh a repository copy from its master first.
- Give each one a result:

| Result | When | What to write |
|---|---|---|
| `met` | something shows it for this board with this BOM | the basis (analysis, simulation, inspection, or test on hardware) and the file and section |
| `failed` | a value is outside the limit | the value and the limit |
| `not_shown` | nothing shows it yet | what will show it and when, for example a bench test at bring-up |
| `not_applicable` | the requirement is about something this board does not carry | why |

- **Look, do not recall.** Open the evidence and read the number. An analysis of another variant, or from before a
  part changed, is not evidence. "Partly met" is `not_shown`; a doubtful `not_applicable` is `not_shown` too.
- **Requirements about all parts** (derating, temperature range, grade) are checked over the whole BOM, worst case,
  small resistors and capacitors in switching circuits included.
- **A failure stops the release.** Fix it in the design and regenerate, or ask the board's owner for a waiver. Only
  the owner waives: record who, when, where they said it and why under `waived`.
- `not_shown` does not stop the release. Name those requirements when you ask for the sign-off.
- After any change to the board, the BOM or the requirements, run `draft` again: it keeps what still holds and blanks
  the rest.

## 4. The quote must confirm, in writing

- the stack-up (their equivalent, approved by you);
- finish, copper weight, via-in-pad;
- each relaxed rule;
- assembly of the special parts;
- electrical test;
- lead time, and any substitution of parts (none without approval).

## 5. Record the release: `tools/fab_report.py OUT/<board>-<vendor> --board BOARD.kicad_pcb --stock <snapshot>.json --ready ready.json --netcheck OUT/<board>-<vendor>/gerber_netcheck.txt`

- First check the files the board house builds from, not the design: `python tools/gerber_check.py netcheck
  OUT/<board>-<vendor>/<board>-gerbers.zip --ipc OUT/<board>-<vendor>/<board>.ipc > OUT/<board>-<vendor>/gerber_netcheck.txt`
  (needs numpy, Pillow, scipy: `pip install -e ".[fab]"`). It rebuilds connectivity from the Gerber copper and the
  plated drill hits and compares it with the IPC-D-356 netlist. The report fails on any short, open, pad without copper
  or undrilled through pad, or when the zip or netlist changed after the check. Designed shorts through net-tie parts
  (`--net-tie`, default `NT*`) are listed as `NET_TIE`: check each one is a part you placed on purpose. Use
  `gerber_check.py render` for a print preview and `gerber_check.py diff OLD NEW` when a package is regenerated.
- Run `fab_ready.py ... --json ready.json` first so the report carries the readiness table and the rules the
  vendor must confirm; add `--drc`, `--layout-pass` and `--quote` when you have them.
- It fails without a complete requirements check (3b) or with an open failure, and prints the requirements table.
- It writes `MANIFEST.sha256` (every file to be sent, hashed) and `FAB_REPORT.md` (generated: board commit and
  hash, requirements, readiness, stock buckets with every line that is not PASS, cost with sources, result). The manifest's own
  hash is the **manifest digest**.
- A person approves the order against that digest (a sign-off file naming it). Any change to the board or a
  package file changes the digest, so an old sign-off cannot carry over to new files.
- Keep the quote and the vendor's written confirmations with the release. A later
  change to the board makes the release stale: re-run from step 2.
- Stop before payment. Ordering and paying is the person's own step in their own vendor account.
- Announce each step of the release (opened, package regenerated, signed off, quote loaded, ordered, closed) where
  the design repo's rules say (for example a team chat channel for fab releases): repo, PR link, state change and
  what the reviewer must do, with no quote prices or controlled content. If you can't post there, say so in the PR
  so a person can.
