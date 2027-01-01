<!-- doc: title="RF layout: shielding cans, via fences and transmission lines" status=current date=2026-12-23 owner=boltz-jl -->
# RF layout: shielding cans, via fences and transmission lines

Generic lessons from the RF board of a private design (about 2.3 GHz, 2026-12): what to do, why, and how sure
(*measured*, *observed*, *reference*). Related: the stitching-pitch rule in [routing_practice.md](routing_practice.md),
the EMC analysis (item 22) in [analysis_checklist.md](analysis_checklist.md), the solvers in
[simulation_tools.md](simulation_tools.md).

## Shielding-can walls on a fenced land

- **The slot rule of thumb underestimates a can wall soldered to a fenced land by about 18-25 dB** (1.0 mm via
  pitch; 14-21 dB at 1.5 mm). The usual
  estimate treats a via fence as a row of slots: one row at λ/20 gives about 32 dB, a second row about +6 dB.
  An openEMS model of a can cross wall soldered to a 1.0 mm land on a thin (0.254 mm) substrate over a solid
  ground plane, with one via row in the land, gave 50 dB at 2.3 GHz and 47 dB at its third harmonic against 32
  and 22 dB from the rule (1.0 mm pitch); 42 / 39 dB against 28 / 18 dB at 1.5 mm pitch; and a second, staggered
  row added at least 14 dB, not 6. The field has to pass between the vias *and* along a parallel-plate channel
  under the land that is far below cut-off. Use the rule as a lower bound for ranking pitches (1.0 mm was about
  8 dB better than 1.5 mm in both), and simulate before adding a second row or a costlier option only to close a
  rule-of-thumb gap. *observed (openEMS FDTD; mesh 0.1 and 0.05 mm within 2.6 dB; numerical floor about -115 dB)*
- **The vias make the wall, not the metal.** The same wall on a land with no vias gave only 6 dB more isolation
  than no wall at all, and the land, grounded only at its ends, resonated as a slot line (three modes between 3
  and 9 GHz on a 33 mm land, one coupling at -18 dB). Keep the land vias continuous; where a line crosses the
  wall, keep them up to that line's own fence. A gap in the fence is the weak point. *observed, same model*
- **An opening for a line through the wall (a "mouse-hole") is the weak point of a two-row wall.** A 2.0 x 0.6
  mm opening cost about 20 dB at the third harmonic against the closed wall, and made a second row worth
  nothing. A grounded coplanar line through it passed with 0.2 dB loss and an unchanged match. Keep openings no
  larger than the line needs, and leave them out where no line crosses. *observed, same model*
- **Lid vents of 1.0 mm leak 70-92 dB less than an open lid** at 2.3 GHz in the same model; a vent next to a
  line end leaked about 20 dB more than one beside the line's middle. Place vents away from line ends rather
  than counting them. *observed, same model*

## Transmission lines on the stack-up

- **bdgen's impedance model has only symmetric IPC-2141 stripline and microstrip.** `bdgen/stackup.py` has no
  grounded coplanar waveguide (GCPW), no asymmetric (offset) stripline and no field solve, so an RF line on an
  outer layer with coplanar grounds, or a signal between two planes at different distances, has no model there
  (BDG-O-005). Use the closed forms for the structural check only and solve each net class with a 2-D field
  solver ([simulation_tools.md](simulation_tools.md), "2-D cross-section"). Check the result against the fab's
  own solver: fabs etch a trapezoid, so their width for the same impedance comes out slightly wider than a
  rectangular-copper solve. *observed, 2026-12*
