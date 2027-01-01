<!-- doc: title="Simulation tools that run from the command line" status=current date=2027-01-01 owner=boltz-jl -->
# Simulation tools that run from the command line (open source or free)

A toolchain proven on a private design (2026-11) on Windows, without admin rights or GUIs. A design records the
exact versions, URLs and sha256 in its own `sim/TOOLS.md`. Download each file into its own new empty folder, and
read untrusted files with `python -I`.

| need | tool | licence | notes |
|---|---|---|---|
| circuit simulation (SI, regulator loops, power transients) | **ngspice**: KiCad bundles `ngspice.dll`; drive it from Python with a small ctypes binding | open source | XSPICE `s_xfer` is not in KiCad's build: write compensator zeros as B-sources with current sensing. Vendor PSpice models need `set ngbehavior=ps` in a `.spiceinit`, plus a small load-time translator for `IF()`, `VSWITCH`, `TABLE` and `TC=` |
| vendor transient models | TI PSpice models (product pages) | free | some are encrypted and will not run in ngspice (on one board, an eFuse model); many LDO and supervisor models are plain text but behavioural (no control loop), so check what a model models before trusting a result |
| board thermal, modal and vibration | **Elmer FEM** (the official "nogui-nompi" Windows zip) with **Gmsh** (pip) | open source | a layered 3-D board model on a 0.5 mm grid runs in about a minute per case. Copper fill per cell comes from plotted Gerbers. In-plane conductivity of a partly filled copper layer is about 390 · f / (2 − f) W/m·K |
| modal (alternative) | CalculiX | open source | the project publishes source only; Windows binaries are third-party builds, so prefer Elmer's eigen solver |
| full-wave EM (via transitions, plane resonance, cross-checks) | **openEMS** + CSXCAD, with Antmicro's **gerber2ems** (board files to a simulation; it also needs **gerbv**) | open source | the Python wheels are built for newer Python versions; a portable interpreter from `uv` works, but remove any registry key it adds. gerber2ems packaging can miss `guidelines.yml`: copy it from the same source archive |
| S-parameters | **scikit-rf** | open source | |
| 2-D cross-section impedance (GCPW, offset stripline, coupled pairs) | a small quasi-static finite-difference Laplace solver in numpy/scipy (about 200 lines: graded grid, one permittivity per cell, C with the dielectrics and C0 in air, Z0 = 1/(c·sqrt(C·C0)), odd/even modes for pairs) | own code | validated at 0.5 % against Hammerstad-Jensen for a W/h = 2 microstrip; every net class of an 8-layer board solved in about a minute. Limits to state: rectangular copper, no dispersion or glass weave. bdgen's own `stackup.py` has closed forms only (knowledge/rf_layout.md). *measured, a private design, 2026-12* |
| SerDes channels with equalisation | **PyBERT**, published on PyPI as `PipBERT` | open source | the PyPI name `PyBERT` is an unrelated package: install `PipBERT`. Runs headless (`pybert sim cfg.yaml`) with `QT_QPA_PLATFORM=offscreen`. Use a short venv path on Windows (260-character limit) |
| power-supply loops (vendor) | MPLAB Mindi (Microchip, SIMetrix/SIMPLIS); LTspice (Analog Devices) | free, not open | GUI tools. Use them when the vendor's model exists only in their format |

## Habits

- **Validate every model against its own datasheet first:** a start-up time, a threshold, a transient figure.
  Only then trust it on the board.
- **Calibrate when a parameter is unpublished.** For example, fit an averaged regulator model to the datasheet's
  load-step figure, and state that the result is calibrated, not measured.
- **Keep regenerable waveforms out of the repo**: scripts, decks, results summaries and plots in, raw waves out.
- **Report each analysis with "Result:" lines**, so stage gates can read them.
- **Set `OPENBLAS_NUM_THREADS=1` and `OMP_NUM_THREADS=1` for numpy/scipy jobs under a memory cap.** On a 24-thread
  laptop OpenBLAS reserved 0.76-2.7 GB of buffers per process before the solve began, so jobs capped at 1 GB failed
  or hung; with one thread the same solves fit. *measured, a private design, 2026-12-14*
- **ngspice lossless T lines (`T` elements) on long multi-section channels: set REL = ABS = 10.** With the default
  REL = ABS = 1 every T line sets a breakpoint at each slope change of its delayed waveform; these multiply between
  sections and via LC, and the time step collapses (100 ns of an 8-element channel took 0.7 s, 800 ns did not end
  in 5 min). REL = ABS = 10 finished a 4 µs run in 15 s, with eyes within 0.4 mV of the default on the links that
  finish both ways. Check that agreement on your own links. A coarse time step is not a substitute: 0.1-0.5 ns steps
  on 10-120 ps lines gave invalid eyes (0 mV, 22 V, 1e16 mV); keep the step under the shortest line delay.
  *measured, ngspice (KiCad 10 build), 2026-12*
- **Porting a behavioural ngspice deck to LTspice batch.** Decks with bistable states (latches, hiccup logic) found
  a different operating point in LTspice and started in the wrong state. Give LTspice a full `.nodeset` taken from
  ngspice's operating point, and convert the syntax: `pwl()` in B-sources to `table()`, the ternary `a ? b : c` to
  `if(a, b, c)`, and `&&` / `||` to `&` / `|`. Compare one case in both simulators before trusting the batch.
  *observed, LTspice 26, 2026-12*
- **Run openEMS under WSL with the load capped, one solver at a time.** A laptop crashed (bug check) under
  sustained all-core solver load. A runner script that held it: openEMS at **at most 4 threads**, pinned to 4
  cores (`taskset`), `OMP_NUM_THREADS = OPENBLAS_NUM_THREADS = MKL_NUM_THREADS = 1`, `nice 10`, a cgroup v2
  memory cap (`memory.max`, with `memory.high` at 95 %), one run at a time through `flock` on a lock file
  shared by every repo that runs solvers, field data written to scratch in the Linux home (only small
  S-parameter files into the repo), and a `--bg` mode with `setsid nohup` and a dated log. 27 runs of 0.05-2.65 M
  cells took 0.1-6 min each with this set-up, about 1 h in all. *observed (the crash) and measured (the runs), a
  private design, 2026-12*
- **Make solver scripts check their environment and say what is missing.** EM scripts written on one machine
  expected a named WSL distribution with openEMS under a fixed home path, which another machine did not have.
  Put the environment (distribution, install path, Python env, versions) in the analysis's header, read paths
  from variables with defaults, and fail at start with a one-line message naming what is absent. *observed, 2026-12*

## Full-wave EM with openEMS: checks that caught wrong results

Lessons from antenna and transition models at about 35 GHz in a private design (2026-12 to 2027-01). Each wrong run
below ended normally and wrote a result file.

- **Refuse a mesh whose two closest lines are far closer than the finest cell you meant.** Dimensions from an
  optimiser, unrounded, met the same height rounded in another place. Two mesh lines ended about 0.00002 mm apart, the
  time step collapsed, and the step limit was reached before the pulse had passed through the model. The run still
  wrote a reflection and a gain. Round the free dimensions to what the process can make, keep laminate thicknesses at
  their real value, round the mesh coordinates and merge lines closer than a limit. Print the least line spacing and
  stop below the limit. *observed*
- **Put a mesh line exactly on the source plane and assert that energy entered.** A port whose excitation plane fell
  between two mesh lines excited nothing: the energy stayed at zero and the reflection was 0/0. It appeared and
  vanished with small changes of the dimensions, so some candidates of a search were invalid and others not. Put the
  source at a fixed round coordinate, add that coordinate to the mesh, and assert finite port signals. Treat the
  message "Unused primitive" for the excitation as an error. *observed*
- **Read how the run ended.** "Max. number of timesteps was reached" means that the end criterion was not met. Check
  the final energy, and how many excitation lengths the step limit covers, before using a result. *measured*
- **Name the mesh error before trusting a tuned match.** A coaxial transition tuned to -23 dB on a 0.25 mm mesh gave
  -20 dB at 0.2 and 0.15 mm and -19 dB at 0.11 mm, with the worst frequency at the other end of the band. Search on a coarse mesh, repeat the
  winner on two finer meshes, and quote those. *measured*
- **A unit cell in an infinite array does not clear the finite array.** A narrow notch just above the band in the unit
  cell moved towards the band in finite arrays. An 8 by 8 array lost about 7 dB there on its only mesh; in a 2 by 2
  array the loss shrank from 9 to 1 dB as the mesh was refined. Run a small finite array, on at least two meshes, before
  tuning the cell further. In another array of the same work, removing all reflection would have recovered only 1 dB of
  a 1.7 dB shortfall: split the loss into reflection, feed and radiation before optimising one of them. *observed*
- **Rank candidates with the model that will judge them.** A fast mode-matching model treated a lens as a thin sheet
  and predicted 87 % aperture efficiency where the full-wave model gave about 60 %. It also hid the variable that
  decided the result (length, not width). Use the fast model to shape a candidate, and compare sizes full-wave.
  *measured*
- **For a smooth response, descend on the complex reflection.** Nine dimensions of a coaxial transition: differential
  evolution had reached -11 dB after 33 runs, too few for nine dimensions. From a start at -11 dB, a linear model of the
  complex S11 from one small step per dimension, a minimax step inside a trust region and four trial step lengths
  reached -23 dB in about 40 runs (200 s, four at a time with one thread each). Fit the complex value, since the level
  in dB is not linear. It finds a local optimum, so give it a reasonable start. *measured*
