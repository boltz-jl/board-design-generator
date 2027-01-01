<!-- doc: title="Part verification: the right part, the right footprint, the right datasheet" status=current date=2027-01-01 owner=boltz-jl -->
# Part verification: the right part, the right footprint, the right datasheet

A board can pass ERC, DRC and every routing check while a footprint is wrong for the part that will be
soldered to it. This note is what a full datasheet pass over a private design (about 120 part numbers,
800 placed parts) found, in generic form. Confidence: **measured** for findings 1-7 (each found and
confirmed against the manufacturer's drawing, numbers compared), **observed** for 8-9 (resolved by
independent sources, vendor confirmation pending). The tools are `tools/part_register.py` (a register with a gate)
and `tools/pad_coverage.py` (footprint pads that no symbol pin covers); the procedure is in the
`part-intake` skill.

## What "exact" must mean

A placement script that maps BOM package strings to library footprints will mark most parts "exact" because
the package name matched ("SOIC-14", "QFN-24 4 x 4"). That is a name match, not a check. Keep four bases
apart in the register:

| basis | meaning |
|---|---|
| custom-from-datasheet | footprint drawn from the manufacturer's land pattern, with document and page |
| library-from-datasheet | library footprint, compared number by number with the manufacturer's drawing |
| library-by-package-name | library footprint chosen by name only: **not verified** |
| approx | a stand-in (another vendor's part of similar size); always wrong until proven otherwise |

Only the first two count. Standard EIA chip passives (0402, 0603 ...) are the one exception: record them as
"n/a (EIA size)" and move on.

## Findings, in order of how often they bite

1. **Stand-in footprints from another vendor.** A power inductor sat on a similar-size inductor footprint
   from a different maker. The body was 1 mm longer, so the pads stopped short of the terminals: the solder
   would have wetted only their inner edge. Compare the terminal span (body length, terminal length) with
   the pad span, not just the body outline.
2. **The ordering code selects the package variant.** One letter pair in a memory part number meant the
   "small flag" DFN (exposed pad 2.0 mm square) instead of the standard DFN (4.0 mm); the library footprint
   was the standard one, so three quarters of the centre-pad paste would land on bare mould compound. Decode
   the whole part number against the ordering table before choosing the footprint, every time. The same
   decode finds grade (commercial vs automotive), flash type (MLC vs pSLC), plating and temperature range.
3. **Exposed pads: compare paste with package metal, not with the copper.** A regulator footprint copied
   from a vendor's own evaluation board had a tab land about twice the package's exposed metal, with full
   paste. Works on a bench board, gives solder balls and a floating part in production. The vendor's newer
   datasheet had a segmented land pattern; use it.
4. **Library footprints can be wrong for the current drawing.** A board-to-board socket's library footprint
   had its pad rows a few tenths of a millimetre inboard of the manufacturer's recommended layout; the tails
   would have overhung the pads. A vendor-named library footprint is still a transcription.
5. **Option letters that look like features.** In one connector part number the letter after the lead
   style was the plating code, not the latch option it resembled; the latch option sits in a different field.
   Read the ordering-code diagram, field by field.
6. **Low-ohm shunts.** A milliohm current-sense resistor on a generic 2512 footprint: the pads covered only
   part of each terminal and the gap was far wider than the maker's land, which changes the effective
   resistance and so the current threshold built on it. Use the maker's land for that resistance range and
   take the Kelvin sense from the inner pad edges.
7. **Pin tables that drop balls.** A 153-ball memory's pin table in the design omitted one of six core
   ground balls; the footprint had the pad, the netlist did not, so the pad floated. `pad_coverage.py`
   finds this class: footprint pads with no symbol pin.
8. **Vendors disagree on SOT-23 pin order, and so do family members in one datasheet.** A supervisor
   family's table had two columns with different pin orders. Confirm the column for the exact part, then
   check the netlist pin by pin.
9. **Datasheets contradict themselves.** A 2025 regulator datasheet's pin table put COMP on a pin its own
   top-view figure marked NC, and left three pins out of the table. Another land-pattern table gave a pad
   spacing that disagreed with its own drawing and clearance rule. Resolve with independent sources (the
   figure, an older revision, the vendor's evaluation board), record the conflict in the register, and
   ask the vendor when the pin carries something that matters (a compensation pin does).
12. **Never put a data line on a shared connector pin that another unit uses for a safety function.** One board took
   the standard header's radio UART pins for its radio while the shared system interface document had given the same two pins
   to another unit's fire-enable and re-arm lines. A UART transmitter idles high and would have driven a
   fire-enable input. Check every connector pin against the system ICD, not the header standard's default
   names. Resolve the clash so no safety line shares a pin with anything else. Where the data line must keep
   the header standard's position (so bought boards plug in unmodified), move the safety line, preferably
   off the shared bus to the owning unit's internal connector. *observed, a private design, 2026-11*
11. **Read the manufacturer's use restrictions as well as the grade.** An AEC-Q200 inductor's datasheet
   disclaimer required case-by-case written authorisation, with a cross-waiver, for use in aircraft and
   similar applications. Another part's "automotive" grade could not be confirmed from the maker's own pages. For a
   high-reliability build, record each part's restricted-use clause in the register, and collect the
   authorisations before the production BOM is frozen. *observed, a private design, 2026-11*
10. **Reference dimensions on land-pattern drawings: centre to centre or edge to edge?** A 4 x 4 mm QFN's
   example board layout gave "(3.7)" across the land rows. Read as the outer land edges, it put the 0.7 mm
   lands' inner ends exactly on the thermal pad's edge, and DRC shorted all 20 lands to the pad. Read as land
   centre to centre, the inner land end met the terminal's inner end on the package outline and left 0.35 mm
   to the pad (measured: found by DRC on a private design). After generating any QFN/DFN footprint, check
   three numbers against the package outline: the land's inner end against the terminal's inner end, the
   land-to-thermal-pad gap (at least 0.2 mm), and the outer land end just past the body.
13. **A BGA footprint chosen by ball count and matrix can be the wrong pitch and body.** A 484-ball, 22 x 22
   package exists both at 1.0 mm pitch on a 23 mm body and at 0.8 mm pitch on a 19 mm body. An FPGA's
   footprint was picked by name and ball layout ("BGA-484 22x22") and was the 1.0 mm / 23 mm one; the ordered package was 0.8 mm / 19 mm. Nothing compared pitch or body with the vendor's package
   table, and the error would have reached placement, escape planning and the via grid. Before accepting any
   BGA footprint, read pitch, body size and ball matrix from the vendor's package table for the exact package
   code and compare all three. *observed, a private design's part intake, 2026-12*
14. **Feed `pad_coverage.py` the kicad-cli netlist, not bdgen's.** bdgen's own netlist writer
   (`write_netlist`) lists only connected pins, so every unconnected symbol pin shows up as "pad without a
   pin". A gate that ran it on bdgen's netlist gave false findings; on the netlist exported by
   `kicad-cli sch export netlist` (unconnected pins included as `unconnected-(...)` nets) it gave none.
   *measured, a private design, 2026-12*
15. **A soldered standoff needs copper, not a drawing of a ring.** A carrier's card standoffs were to be soldered in.
   The board had plain 4.2 mm cut-outs; the 7 mm ring existed only on a drawing layer. DRC, netlist parity, the
   copper plots, the mechanical clash check and the 3D pictures all passed, and a reviewer who read the drawing
   confirmed the ring. Make soldered hardware a part of the schematic, with a plated hole or a surface land, an open
   mask and a ring of the maker's size, and run `tools/mount_check.py BOARD --solder "MP*" --expect N` in the
   layout gate: a cut-out is no part, so only the expected number shows that one is missing. Adding the rings
   later moved 20 track corners of six nets. *measured, a private design, 2026-12*

## Headline figures against the curves and the guaranteed columns

- **Read gain, output power and loss from the curve at your own frequency and temperature.** An amplifier's front-page
  gain was its value at the best frequency; in the band used the curve gave about 2 dB less. With every stage taken from
  its curves, the chain was about 5 dB short of drive and needed a second amplifier. *observed, a private design, 2026-12*
- **Carry two numbers for each limit: typical and guaranteed.** A short RF cable was 0.5 dB typical in the band used and
  1.14 dB at most over the maker's wider band. State which one the budget uses, and show what the worst case does to the
  margin. *observed, same*
- **The same pin-out does not mean the same speed.** A one-bit level translator from a slower logic family sat on a data
  line, beside an eight-bit part of a faster family that carried the clock. Compare the guaranteed data rate and the
  delay spread of each translator at your two supply voltages. *observed, same*

## Where datasheets come from (and what is not one)

- Distributor "datasheet" links can serve a brochure or a company product overview; one parts site served
  the same 16-page overview for two different part numbers. Check that the document names the part and has
  a package drawing before recording it.
- A sister product's specification in the same JEDEC package (same MO number) can verify the package and
  ball map, but not the part's own electrical or temperature limits. Record it as such.
- IBIS models: a model for the same configuration in a different package is usable for the driver; the pin
  numbers are not.
- Which vendor hosts serve PDFs to a script and which refuse (403, bot checkpoints, HTML error pages with
  HTTP 200) changes over time; the current list is in the `datasheet-source` skill. Ask a person early for the
  refusing hosts: they download in seconds what a script cannot. *observed, 2026-11 and 2026-12*
- Keep the PDFs out of git (they are large and some are not redistributable); the register carries title,
  revision, URL and SHA-256 so anyone can fetch the same file and prove it is the same.

## The register and the gate

`tools/part_register.py` keeps one row per part number: manufacturer, refs, package, footprint, basis,
datasheet title and revision, URL, local file, SHA-256, land-pattern check (match / mismatch / not done /
n/a) and notes with the numbers compared. `gate` fails while any non-passive part is not "match", or a
recorded file is missing or has a different hash. Run it, and `pad_coverage.py`, before a board is sent out.
