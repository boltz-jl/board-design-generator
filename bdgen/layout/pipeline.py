"""The place-and-route flow, as one callable staged pipeline.

    [ schematic netlist ]
              |
              v
    [ cluster coplanar / functional blocks ]   Louvain / Leiden over a weighted
              |                                component graph
              v
    [ anchor connectors, place the central IC ] mechanical contracts are inputs,
              |                                 not outputs
              v
    [ floorplan the functional blocks ]        one region per declared block,
              |                                sized by courtyard area, placed
              |                                by recursive bipartition
              v
    [ global placement ]                       NS-Place coordinate descent:
              |                                wirelength, density, net-separation
              v
    [ legalise ]                               relative-position constrained
              |                                separation
              v
    [ repair declared constraints ]            stage 5, feasibility.py
              |
              v
    [ route ]                                  route_stage(): pairs coupled and
              |                                length-group / critical nets
              |                                first, then the rest; final
              |                                pass; skew and length tuning;
              |                                a geometric gate on the copper
              v                                it created
    [ routed layout ]                          stop_after="route" (needs stack)

Each stage records its own metrics and provenance on the :class:`Layout`, so a
result can be read back stage by stage rather than as one number.  That matters
because the stages trade against each other: global placement's wirelength is
not achievable, and legalisation's is, and reporting only the first is how a
placer flatters itself.
"""
from __future__ import annotations

import copy
import time

from bdgen.layout import analytic, cluster as cluster_mod, cost as K, legalize \
    as legalize_mod, seed as seed_mod
from bdgen.layout import constraints as constraints_mod
from bdgen.layout import floorplan as fp_mod
from bdgen.layout.model import Board, Layout, LayoutContext


#: Board outline used when a design declares none.  Kept equal to the emitter's
#: ``kicad_pcb.DEFAULT_OUTLINE_MM`` on purpose -- a placer optimising against a
#: different outline than the board file declares is optimising a fiction.
def default_board() -> Board:
    from bdgen.backends.kicad_pcb import DEFAULT_OUTLINE_MM
    w, h = DEFAULT_OUTLINE_MM
    return Board(w, h, origin_note=(
        "fallback outline: the bundled example's published outside "
        "dimensions (its DECISIONS D-010); declare the board's own outline"))


def context(design, board: Board = None,
            ignore_power: bool = True) -> LayoutContext:
    return LayoutContext(design, board or default_board(),
                         ignore_power=ignore_power)


def ownership_pairs(design) -> list:
    """``[(aux_ref, parent_ref)]`` from what the design records.

    Reads ``Instance.attributes["decouples"]``, which the builder sets when a
    support part is created and ``builder.resolve_ownership()`` fills in
    otherwise.  Uses the design's own record rather than
    ``graph.assign_decoupling()``'s reconstruction, because a stated owner is
    better evidence than a derived one -- see DECISIONS D-009.
    """
    out = []
    for ref, inst in sorted(design.instances.items()):
        owner = inst.attributes.get("decouples")
        if owner and owner in design.instances and owner != ref:
            out.append((ref, owner))
    return out


#: Pad count above which a part is a "large BGA" whose decoupling is moved to
#: the back of the board.  200 admits the FCVG784 (784 balls) and excludes
#: every QFN and connector on this design; a part below it is small enough
#: that its decoupling is not what is crowding its escape.
DEFAULT_BACKSIDE_BGA_PADS = 200


def backside_decoupling(design, ctx, layout, min_pads: int) -> dict:
    """Move a large BGA's decoupling capacitors to the back, in place.

    Returns ``{owner: count}``.  The capacitor keeps its x and y -- see the
    module note for the two variants that move it further and measure worse.
    A part is a capacitor's owner when the capacitor says so
    (``attributes["decouples"]``), the same statement
    :func:`ownership_pairs` reads.
    """
    if not min_pads:
        return {}
    big = {ref for ref, g in ctx.geom.items()
           if sum(1 for q in g.pads if q.electrical) >= min_pads}
    out = {}
    for ref, inst in design.instances.items():
        owner = inst.attributes.get("decouples")
        if owner not in big or ref not in layout.placements:
            continue
        p = layout.placements[ref]
        if p.side != "top" or p.locked:
            continue
        layout.place(ref, p.x, p.y, p.rotation, side="bottom")
        out[owner] = out.get(owner, 0) + 1
    return out


def run(design, board: Board = None, *, algorithm: str = "auto",
        resolution: float = 1.0, iterations: int = 120, seed: int = 0,
        ns_pairs: int = 800, try_sides: bool = False,
        clearance: float = legalize_mod.DEFAULT_CLEARANCE_MM,
        weights: K.Weights = None, verbose: bool = False,
        stop_after: str = "constraints", constraints=None,
        mechanical=None, enforce_constraints: bool = True,
        joint_moves: bool = True, incremental_gate: bool = True,
        spread0: float = None, floorplan: bool = None,
        backside_bga_pads: int = DEFAULT_BACKSIDE_BGA_PADS,
        stack=None, route_options: dict = None,
        route_weight: float = None, route_rules=None,
        route_field_options: dict = None) -> tuple:
    """Run the flow.  Returns ``(Layout, LayoutContext, CompGraph, Partition)``.

    ``stop_after`` is one of ``cluster``, ``seed``, ``global``, ``legal``,
    ``constraints`` or ``route``, so a caller can inspect an intermediate stage
    without re-running the rest.  ``route`` needs ``stack`` (the design's
    stackup) and runs :func:`route_stage` with ``route_options`` as its keyword
    arguments; the default stops before routing, as it always has.

    ``constraints`` was added after the other four and briefly was not in this
    list, which meant the default ``stop_after="legal"`` ran it anyway -- a
    "stop after legalisation" that did not stop after legalisation. Worth noting
    because it is the same shape as the defects this project keeps finding: a
    fact stated in two places, the docstring and the code, with nothing
    comparing them.

    Floorplanning is stage 2b and has no ``stop_after`` value of its own: it
    runs inside ``stop_after="seed"``, because it consumes the locked
    placements that stage produces and produces nothing a caller would want to
    inspect without them.

    ``floorplan`` defaults to ``None``, meaning "on when the design declares
    ``metadata['schematic_blocks']``".  A design that declares none is
    unaffected in behaviour and in timing: no regions, no cost term, no stage.
    Pass ``False`` to reproduce the pre-D-048 flow on a design that does declare
    them, which is how the before/after in that entry was measured.

    ``joint_moves`` (stage 5, default on) lets the constraint repair move a part
    together with the constrained parts in its way when it cannot move alone;
    see :func:`bdgen.layout.feasibility.enforce_joint`. ``incremental_gate``
    (default on) evaluates the repair's rule gate incrementally, confirming
    every acceptance with the full ruleset; it changes how fast the gate is,
    not what it decides. Pass ``False`` to either to reproduce the flow before
    them.

    ``route_weight`` (> 0) makes the routability estimate's overflow a
    placement objective (:mod:`bdgen.layout.routefield`) in the global placer
    and the legaliser; ``None`` reads the spec's ``routability:
    placement_weight`` (default 0, off). ``route_rules`` is the routing
    resource (:class:`bdgen.layout.routability.Rules`); without it the
    signal layers come from ``stack`` and the geometry from the spec's
    ``routability: rules``. ``route_field_options`` are
    :data:`bdgen.layout.routefield.DEFAULTS` overrides.
    """
    stages = ("cluster", "seed", "global", "legal", "constraints", "route")
    if stop_after not in stages:
        raise ValueError("stop_after must be one of %s" % ", ".join(stages))
    want = stages.index(stop_after)
    if stop_after == "route" and stack is None:
        raise ValueError("stop_after='route' needs the design's stackup: pass "
                         "stack=")

    t0 = time.time()
    # A board passed in wins over the emitter default. Until this was wired,
    # the requirements file could declare an outline and the placer would
    # silently ignore it and use kicad_pcb.DEFAULT_OUTLINE_MM -- so the one
    # number the whole placement is measured against was the one number the
    # requirements could not set.
    ctx = context(design, board)
    layout_board_source = "given" if board is not None else "emitter default"
    layout = Layout(design.name, ctx.board)
    layout.provenance["board"] = ctx.board.as_dict()
    layout.provenance["board_source"] = layout_board_source
    layout.provenance["utilisation"] = round(ctx.utilisation(), 4)

    # Every LDO/linear regulator near the load(s) it serves, read straight off
    # the declared power tree -- see constraints.auto_load_proximity for why
    # this is derived rather than hand-declared, and why declaring it (not
    # weighting it) is what makes it actually work. Only added when there is
    # something to add, so a design with no power tree keeps its exact prior
    # behaviour and timing: no synthesized constraints object, no stage 5.
    _auto_prox = constraints_mod.auto_load_proximity(design)
    if _auto_prox:
        if constraints is None:
            constraints = constraints_mod.LayoutConstraints(
                proximity=list(_auto_prox))
            _cons_state = "auto-derived from power tree"
        else:
            constraints = copy.copy(constraints)
            constraints.proximity = list(constraints.proximity) + _auto_prox
            _cons_state = "declared + auto-derived from power tree"
    else:
        _cons_state = "declared" if constraints is not None \
            else "inferred from footprints"
    layout.provenance["constraints"] = _cons_state
    # The constraints object actually enforced (declared, auto-derived, both,
    # or None), so a caller checking ``layout.proximity``/``between``/
    # ``matched_distance`` afterward passes the same thing this run used
    # rather than reconstructing it -- and so it exists to reconstruct at all.
    ctx.constraints = constraints
    layout.provenance["estimated_footprints"] = [
        n for n, _ in ctx.estimated_footprints()]
    layout.provenance["missing_pads"] = [
        "%s.%s (%s)" % (r, p, n) for n, r, p in ctx.missing_pads()]
    per_stage = {}
    # Net importance is needed by the *clustering* graph as well as the placer,
    # so it goes on the context before stage 1 rather than before stage 3.
    table = dict(K.DEFAULT_NET_WEIGHTS)
    # Derived before the declared overrides, so a design can still say something
    # different about a specific clock, but does not have to enumerate them to
    # get the right behaviour. Deriving rather than declaring is the point: every
    # board has frequency sources, the requirement is the same on all of them,
    # and a requirements file that has to list each one will miss one.
    derived = K.frequency_source_nets(design)
    derived.update(K.port_nets(design))
    # `K.supply_nets` is deliberately NOT applied. It is kept in cost.py with
    # this result recorded against it, because the negative is the useful part:
    #
    #   pair       original   weight 18   weight 18, wider threshold
    #   U33-U8       65.4       62.2        72.2
    #   U30-U6       46.5         -         63.2
    #   U28-U4       43.5       48.8        46.7
    #   U29-U5       25.1       20.5        36.5
    #
    # Worse at every setting tried. The reason is the principle in
    # docs/RETROSPECTIVE.md: a soft weight only wins where nothing else is pulling.
    # An oscillator has a total graph edge weight of 4.67 and derived weights
    # move it 26 mm; an LDO sits inside a 28-part power cluster -- the regulators
    # share input rails, so Louvain groups them -- and cluster cohesion beats a
    # single weighted edge. Raising the weight raises the cluster's internal
    # cohesion too, which is why more weight made it worse rather than better.
    #
    # Getting regulators to their loads needs either declared proximity, as the
    # input stage uses, or the shared-supply edges excluded from the clustering
    # graph. Not a bigger constant.
    table.update(derived)
    if constraints is not None:
        table.update(getattr(constraints, "net_weights", {}) or {})
    ctx.net_weights = table
    layout.provenance["frequency_source_nets"] = derived
    layout.provenance["net_weight_overrides"] = sorted(
        getattr(constraints, "net_weights", {}) or {})

    # Mechanical features -- mounting holes, standoff keepouts, shield cans --
    # go on the context before stage 1, like the net weights, so clustering and
    # placement see the same board. Attaching them later would let clustering
    # group parts into a can it is not allowed to occupy.
    if mechanical is not None:
        from bdgen.layout import mechanical as mech_mod
        mech_mod.attach(ctx, mechanical)
        layout.provenance["mechanical"] = mechanical.as_dict()

    pairs = ownership_pairs(design)
    layout.provenance["ownership_pairs"] = len(pairs)
    # A declared Proximity is the same kind of statement as aux ownership --
    # "these two belong together, and the distance is the point" -- so it feeds
    # the same attraction term rather than getting a parallel mechanism.  Without
    # this the constraint was reported by layout.proximity and enforced by
    # nothing, which is how the VCXO ended up 57 mm from the clock generator it
    # feeds while every rule but one passed.
    declared = []
    if constraints is not None:
        for pr in getattr(constraints, "proximity", ()):
            if pr.a in design.instances and pr.b in design.instances:
                declared.append((pr.a, pr.b))
    layout.provenance["declared_proximity"] = len(declared)
    pairs = pairs + declared

    # -- 1. cluster ------------------------------------------------------
    t = time.time()
    part, graph = cluster_mod.cluster(ctx, algorithm=algorithm,
                                     resolution=resolution, seed=seed)
    layout.clusters = part.clusters()
    layout.provenance["cluster"] = part.summary()
    layout.provenance["cluster_notes"] = list(part.notes)
    layout.provenance["graph"] = graph.summary()
    per_stage["cluster"] = round(time.time() - t, 2)
    layout.stage = "cluster"
    if want == 0:
        return _finish(layout, per_stage, t0, ctx, graph, part)

    # -- 2. seed ---------------------------------------------------------
    t = time.time()
    seed_mod.seed(ctx, graph, layout, weights=weights,
                  constraints=constraints, mechanical=mechanical)
    _tag_clusters(layout, part)
    per_stage["seed"] = round(time.time() - t, 2)
    layout.provenance["seed_metrics"] = dict(layout.metrics)

    # -- 2b. floorplan ---------------------------------------------------
    #
    # Runs here and not earlier because it needs the locked placements stage 2
    # produces -- the six end-launch SMAs, the card edge, the mezzanine socket,
    # the fiducials and the JTAG header are inputs, and a region that fights one
    # of them is a region that cannot be honoured. And not later, because the
    # whole point is to bound global placement rather than repair it.
    #
    # `ignore_power=True` drops rail and plane nets from the placement graph, so
    # a regulator and its output capacitor -- which share only a rail -- and
    # every one of the 329 owned decoupling parts enter the optimiser with no
    # connectivity signal at all. That is why the power block spanned 98 x 91 mm
    # of a 102 x 99 mm board while every metric read clean. The decomposition
    # that fixes it is already in the design, declared for the schematic
    # emitter; this reads the same declaration. See floorplan.py and D-048.
    _fp = None
    if floorplan is None:
        floorplan = bool(design.metadata.get(fp_mod.BLOCKS_KEY))
    if floorplan:
        t = time.time()
        _fp = fp_mod.plan(ctx, layout)
        if _fp.regions:
            fp_mod.attach(ctx, _fp)
            layout.provenance["floorplan_seed"] = fp_mod.apply_to_seed(
                ctx, layout, _fp)
        layout.provenance["floorplan"] = _fp.as_dict()
        per_stage["floorplan"] = round(time.time() - t, 2)

    # Placement contracts (bdgen.layout.contracts): envelope keepouts for the
    # legaliser's containment, unpacked regions into the region term. After the
    # floorplan, because a declared region overrides the floorplan's for its
    # parts; the contract cost itself reads `ctx.constraints`.
    if constraints is not None:
        from bdgen.layout import contracts as contracts_mod
        _ci = contracts_mod.attach(ctx, constraints)
        if _ci.get("contracts") or _ci.get("region_parts"):
            layout.provenance["contracts"] = _ci

    # Routability as an objective (bdgen.layout.routefield): off unless the
    # caller or the spec turns it on, so every existing flow is unchanged.
    sec = dict(getattr(constraints, "routability", {}) or {}) \
        if constraints is not None else {}
    if route_weight is None:
        route_weight = float(sec.get("placement_weight", 0.0) or 0.0)
    if route_weight > 0:
        from bdgen.layout import routability as ra_mod
        from bdgen.layout import routefield as rf_mod
        rules = route_rules
        if rules is None:
            rk = dict(sec.get("rules", {}) or {})
            for k in ("p_layer_change", "short_mm"):
                if k in sec:
                    rk[k] = sec[k]
            geom = {k: v for k, v in rk.items() if k in ra_mod.GEOMETRY_KEYS}
            rest = {k: v for k, v in rk.items()
                    if k not in ra_mod.GEOMETRY_KEYS}
            rules = (ra_mod.Rules.from_stack(stack, geom, **rest)
                     if stack is not None else ra_mod.Rules(**geom, **rest))
        ctx.route_field = rf_mod.Field(
            ctx, rules, cons=constraints,
            cell_mm=sec.get("cell_mm", 2.5),
            escape={k: sec[k] for k in ra_mod.ESCAPE_DEFAULTS if k in sec},
            **(route_field_options or {}))
        weights = copy.copy(weights or K.Weights())
        weights.route = float(route_weight)
        layout.provenance["route_objective"] = {
            "weight": float(route_weight), "rules": rules.as_dict(),
            "options": dict(ctx.route_field.opt)}

    if want == 1:
        return _finish(layout, per_stage, t0, ctx, graph, part)

    # -- 3. global placement ---------------------------------------------
    t = time.time()
    # `spread0` is threaded through because it is the only handle on how much
    # of the board the placement uses, and it was not reachable from here.
    #
    # `Weights.density` is the term that equalises bin occupancy, but
    # `Schedule.spread0` multiplies it, so `density=1` is really 0.0005 and
    # even a 160-fold increase in the weight reaches only 0.08 -- measured, and
    # it left the distribution unchanged (band stdev 0.2572 -> 0.2750, the
    # starved top band 0.10 -> 0.08). See D-047.
    #
    # `spread0` was swept when it was tuned and set to minimise *legalised
    # HPWL*. Nothing measured what it does to routing completion, and the
    # setting that sweep rejected (0.08) has net separation 129 against 77.9 --
    # better separated on the very Cheng, Ho & Holtz metric this project cites
    # for "50% fewer vias and 79% fewer design-rule violations". Exposing it
    # makes that question answerable instead of unreachable.
    sch = analytic.Schedule(iterations=iterations, ns_pairs=ns_pairs,
                            clearance=clearance, **(
                                {"spread0": spread0} if spread0 is not None
                                else {}))
    ctx.ownership = pairs
    ctx.matched = [list(md.pairs)
                   for md in getattr(constraints, "matched", ())] \
        if constraints is not None else []
    layout.provenance["matched_sets"] = len(ctx.matched)
    ctx.between = [(bt.ref, bt.a, bt.b, bt.band())
                   for bt in getattr(constraints, "between", ())] \
        if constraints is not None else []
    layout.provenance["between_constraints"] = len(ctx.between)
    analytic.place(ctx, layout, weights=weights, schedule=sch, seed=seed,
                   try_sides=try_sides, verbose=verbose)
    per_stage["global"] = round(time.time() - t, 2)
    layout.provenance["global_metrics"] = dict(layout.metrics)
    if want == 2:
        return _finish(layout, per_stage, t0, ctx, graph, part)

    # -- 4. legalise -----------------------------------------------------
    t = time.time()
    # Declared bus corridors become keepouts for the legaliser, at the end
    # parts' global positions (bdgen.layout.contracts.corridor_keepouts).
    if constraints is not None and getattr(constraints, "corridors", None):
        from bdgen.layout import contracts as contracts_mod
        _ck = contracts_mod.corridor_keepouts(ctx, constraints, layout)
        if _ck:
            ctx.keepouts = tuple(getattr(ctx, "keepouts", ()) or ()) \
                + tuple(_ck)
            layout.provenance["corridor_keepouts"] = [
                (k.name, [round(v, 3) for v in (k.box.x0, k.box.y0,
                                                k.box.x1, k.box.y1)])
                for k in _ck]
    legalize_mod.legalize(ctx, layout, clearance=clearance, weights=weights)
    per_stage["legalize"] = round(time.time() - t, 2)

    if want < 4:
        return _finish(layout, per_stage, t0, ctx, graph, part)

    # -- 5. report feasibility, then repair what legalisation undid ------
    #
    # Legalisation optimises non-overlap and carries none of the declared
    # constraints, so it reliably undoes what the placer earned. Three attempts
    # to fix that inside legalisation failed, and the third made `between`
    # *worse*, because folding a specific requirement into a general cost lets
    # 299 association pairs outvote one term.
    #
    # This runs afterwards instead, per constraint, using an exact position
    # search rather than a gradient, and every move is gated on the full layout
    # ruleset reporting no new error of any kind. That gate is what makes it
    # safe: on this board it accepts moving Y1 to 0.48 mm against a 6 mm bound
    # and refuses the U4 moves because they would push a part into a mounting
    # hole. A repair that trades one rule for another is not a repair.
    # The overlap rescue runs whether or not the design declares constraints.
    # It was inside the `constraints is not None` branch below, which meant a
    # design without a requirements file got the legaliser's best effort and
    # nothing more -- and the legaliser does sometimes give up, honestly, on one
    # part out of several hundred. 3.23 mm2 of overlap between a locked barrel
    # jack and a free rail monitor sat in the unconstrained path for exactly that
    # reason.
    try:
        from bdgen.layout import feasibility as _feas
        _rescued = _feas.rescue_overlaps(ctx, layout)
        if _rescued.get("moved"):
            _refresh_metrics(ctx, layout, weights)
    except Exception as exc:
        layout.provenance["overlap_rescue_error"] = "%s: %s" % (
            type(exc).__name__, exc)

    if constraints is not None:
        t = time.time()
        try:
            from bdgen.layout import feasibility as feas
            findings = feas.check(ctx, layout, constraints)
            layout.provenance["feasibility"] = findings
            rs = None
            if enforce_constraints:
                from bdgen.rules import standard_ruleset
                # Only the layout rules. The gate filters its result to
                # `layout.*` anyway, so running the other 35 -- electrical,
                # power, fpga_io, decoupling, integrity, none of which depend on
                # where a part sits -- was pure cost on every candidate move.
                # It is charged per accepted move, and the pipeline had become
                # slow enough that a placement export stopped finishing.
                from bdgen.rules import RuleSet
                from bdgen.layout.incremental import WARNING_ONLY
                # ... and not the warning-only ones: the gate counts errors,
                # and layout.routability alone costs a fraction of a second
                # per full run, which the gate pays per accepted move.
                rs = RuleSet([r for r in standard_ruleset().rules
                              if r.id.startswith("layout.")
                              and r.id not in WARNING_ONLY])
            if enforce_constraints:
                feas.enforce(ctx, layout, constraints,
                             design=design, ruleset=rs,
                             incremental=incremental_gate)
                # Then a per-part pass. The per-constraint repair above fixes
                # one bound at a time, which is not enough when a part carries
                # several: U4 sits in two proximity bounds and two matched sets,
                # and satisfying either proximity bound alone leaves both
                # matched sets exactly as bad. Optimising them one at a time also
                # lets the second move undo the first.
                #
                # So this searches each involved part's own position against the
                # sum of every constraint it appears in, scored with the rules'
                # own measurement functions -- courtyard gap for proximity,
                # closest pad-to-pad on a shared net for matched distance. Using
                # one measure for both looks harmless and is not: a search scored
                # on courtyard gap drove its penalty to zero while the rule still
                # reported a 4.08 mm spread.
                #
                # A part the single-part search cannot move -- because the
                # constrained part in its way cannot go anywhere alone without
                # breaking its own bound -- gets a joint move: it and its
                # blockers (at most three parts) placed together, scored and
                # gated together.
                feas.enforce_parts(ctx, layout, constraints,
                                   design=design, ruleset=rs,
                                   joint=joint_moves,
                                   incremental=incremental_gate)
            _refresh_metrics(ctx, layout, weights)
        except Exception as exc:      # a repair must never break the flow
            layout.provenance["feasibility_error"] = "%s: %s" % (
                type(exc).__name__, exc)
        per_stage["constraints"] = round(time.time() - t, 2)

    # -- a large BGA's decoupling goes on the back ------------------------
    # Last, because it moves parts and must not be undone by legalisation or
    # constraint repair: a capacitor on the back at the same x and y overlaps
    # nothing on the front, and the two stages above reason in one plane.
    _bs = backside_decoupling(design, ctx, layout, backside_bga_pads)
    if _bs:
        layout.provenance["backside_decoupling"] = _bs
        n = sum(_bs.values())
        layout.provenance.setdefault("notes", []).append(
            "%d decoupling capacitor(s) moved to the back of the board, for "
            "%s" % (n, ", ".join("%s (%d)" % kv for kv in sorted(_bs.items()))))

    # -- routability relief on the final placement ----------------------
    # Stage 5, the overlap rescue and the backside move above are not
    # routability-aware, so with the objective on, small unconstrained parts
    # standing where routing runs short get one last chance to step aside
    # (legalize._route_relief), kept only if no layout rule gains an error.
    if getattr(ctx, "route_field", None) is not None and want >= 4:
        t = time.time()
        try:
            layout.provenance["route_relief_final"] = _final_relief(
                design, ctx, layout, constraints, weights)
        except Exception as exc:      # a relief must never break the flow
            layout.provenance["route_relief_error"] = "%s: %s" % (
                type(exc).__name__, exc)
        per_stage["route_relief"] = round(time.time() - t, 2)

    if want >= 5:
        t = time.time()
        route_stage(ctx, layout, stack, constraints=constraints,
                    **(route_options or {}))
        per_stage["route"] = round(time.time() - t, 2)

    return _finish(layout, per_stage, t0, ctx, graph, part)


def _final_relief(design, ctx, layout, constraints, weights) -> dict:
    """``legalize._route_relief`` on the finished placement, gated.

    Parts a declared constraint or an edge group names are left alone; the
    result is kept only if no ``layout.*`` error rule reports more errors
    than before (the rules stage 5's gate runs).
    """
    from collections import Counter
    from bdgen.layout import feasibility as feas
    from bdgen.layout.incremental import WARNING_ONLY
    from bdgen.rules import RuleSet, standard_ruleset
    field = ctx.route_field
    rw = float(weights.route) * float(field.opt.get("legalize_scale", 1.0))
    skip = set()
    if constraints is not None:
        skip = feas._constrained_refs(constraints)
        for g in getattr(constraints, "edge_groups", ()) or ():
            skip.update(getattr(g, "refs", ()) or ())
    rs = RuleSet([r for r in standard_ruleset().rules
                  if r.id.startswith("layout.") and r.id not in WARNING_ONLY])

    def errors():
        rep = rs.run(design, {"layout": layout, "layout_ctx": ctx,
                              "constraints": constraints})
        return Counter(v.rule for v in rep.errors)

    before = errors()
    keep = copy.deepcopy(layout.placements)
    st = K.PlacementState(ctx, layout)
    field.refresh(st)
    cost0 = field.rep.cost()
    out = legalize_mod._route_relief(
        st, ctx.board, legalize_mod.DEFAULT_CLEARANCE_MM, (field, rw),
        skip=skip)
    st.store(layout)
    after = errors()
    worse = sorted(r for r in after if after[r] > before.get(r, 0))
    if worse:
        layout.placements = keep
        out["reverted"] = worse
    else:
        _refresh_metrics(ctx, layout, weights)
        field.refresh(K.PlacementState(ctx, layout))
        out["estimate_cost"] = [round(cost0, 4), round(field.rep.cost(), 4)]
    return out


# --------------------------------------------------------------------------
# Stage 6: routing
# --------------------------------------------------------------------------

#: categories of :func:`bdgen.layout.critical.classify` routed ahead of the
#: rest (pairs are handled as pairs, power by its own class at the end)
FIRST_CATEGORIES = ("memory", "clock", "sense")


def route_stage(ctx, layout, stack, *, constraints=None, pairs: dict = None,
                class_gaps: dict = None, critical_first: bool = True,
                tune: bool = True, gate: bool = True, tune_options=None,
                **route_kwargs) -> dict:
    """Route a placed layout as one stage, and report what it achieved.

    In order:

    1. **Inventory.**  Differential pairs (:func:`bdgen.layout.pairs.inventory`:
       the netlist's ``diff_pair`` tags, ``routing.pairs`` from the
       requirements, ``_P``/``_N`` names with both halves present) and the
       length groups of ``constraints.routing``.
    2. **Route, critical first.**  Pairs and length-group members are attempted
       before every other net, then the nets
       :func:`bdgen.layout.critical.classify` puts in :data:`FIRST_CATEGORIES`,
       then the router's own criticality order.  Pairs are routed coupled
       (:mod:`bdgen.layout.pairs`); one that cannot be falls back to two
       single-ended routes and is reported.  The router's final pass on the
       finished grid (``final_passes``) and, when asked, its pad-to-plane vias
       (``plane_vias``) are the completion steps of
       knowledge/routing_completion.md that run in memory; the ones that need
       a KiCad board (``tools/hop_router.py``, ``tools/stitch_pads.py``) run
       after the board is written.
    3. **Tune.**  Intra-pair skew, then length groups
       (:mod:`bdgen.layout.lengthmatch`), with tolerances from the
       requirements.
    4. **Gate.**  Every track and via is checked against every pad, track, via
       and hole with exact geometry (:mod:`bdgen.layout.copper`).  The stage
       made all of that copper, so any finding is its own: the offending net
       (the less critical of two; a pair as a whole) is taken up again and
       reported unrouted, until nothing is left.  The stage never leaves a
       rule finding it created.

    ``route_kwargs`` go to :func:`bdgen.layout.route.route` (widths, layers,
    fanout, ...).  ``class_gaps`` gives pair gaps by class; a pair's gap is
    taken from ``routing.pair_gap_mm`` (pair name, class, default), then
    ``class_gaps``, then the clearance.  Returns the report, which is also
    ``layout.provenance["route_stage"]``; :func:`summary` prints it.
    """
    from bdgen.layout import copper, critical, lengthmatch
    from bdgen.layout import pairs as pairs_mod
    from bdgen.layout import route as route_mod

    routing = getattr(constraints, "routing", None) if constraints else None
    design = ctx.design
    routable = list(ctx.routable_nets)
    inv = pairs if pairs is not None else pairs_mod.inventory(
        design, routable, getattr(routing, "pairs", ()) if routing else ())
    clearance = route_kwargs.get("clearance_mm",
                                 route_mod.DEFAULT_CLEARANCE_MM)
    gaps_tab = dict(getattr(routing, "pair_gap_mm", {}) or {}) \
        if routing else {}
    cg = dict(class_gaps or {})
    coupled = {}
    for name, (p, n) in inv.items():
        net = design.nets.get(p)
        cls = (net.net_class if net else "") or "default"
        gap = (gaps_tab.get(name) or gaps_tab.get(cls) or cg.get(cls)
               or gaps_tab.get("default") or clearance)
        coupled[name] = (p, n, gap)
    if cg:
        route_kwargs.setdefault("class_gaps", cg)

    # what goes first: pairs, length-group members, critical categories
    pair_of = {}
    for name, (p, n) in inv.items():
        pair_of[p] = name
        pair_of[n] = name
    first = []
    for name, (p, n) in sorted(inv.items()):
        first += [p, n]
    for g in (getattr(routing, "length_groups", ()) if routing else ()):
        for kind, m in lengthmatch.group_members(g, set(design.nets), pair_of):
            for x in ((m,) if kind == "net" else inv[m]):
                if x not in first:
                    first.append(x)
    crit = {}
    if critical_first:
        try:
            crit = critical.classify(design, plane_nets=ctx.plane_nets)
        except Exception as exc:      # classification is advice, not a gate
            layout.provenance["route_stage_classify_error"] = str(exc)
    for cat in FIRST_CATEGORIES:
        for n in sorted(k for k, v in crit.items() if v[0] == cat):
            if n in routable and n not in first:
                first.append(n)

    res = route_mod.route(ctx, layout, stack, coupled_pairs=coupled,
                          first=tuple(first), **route_kwargs)
    grid = res.grid
    rules = copper.Rules(
        clearance,
        route_kwargs.get("hole_clearance_mm",
                         route_mod.DEFAULT_HOLE_CLEARANCE_MM),
        route_kwargs.get("hole_to_hole_mm", route_mod.DEFAULT_HOLE_TO_HOLE_MM))

    report = {"pairs_declared": len(inv), "first": len(first)}
    if tune:
        report["tuning"] = lengthmatch.tune(res, ctx, layout, grid, rules,
                                            inv, routing, tune_options)
    if gate:
        report["gate"] = _route_gate(res, ctx, layout, grid, rules, inv,
                                     set(first))
    # final per-pair and per-group figures, after the gate took anything up
    lens = lengthmatch.net_lengths(res)
    routed = set(res.routed_nets)
    tuning = report.get("tuning", {})
    prows = tuning.get("pairs", {})
    pairs_out = {}
    for name, (p, n) in sorted(inv.items()):
        info = dict(res.pairs.get(name, {"coupled": False,
                                         "reason": "not attempted"}))
        tl, src = lengthmatch.pair_tolerance(
            name, (design.nets[p].net_class or "default"), routing,
            None) if name not in prows else (prows[name]["tolerance_mm"],
                                             prows[name]["source"])
        if p in routed and n in routed:
            sk = abs(lens.get(p, 0.0) - lens.get(n, 0.0))
            info.update(skew_mm=round(sk, 4), skew_tol_mm=tl,
                        skew_source=src,
                        skew_ok=None if tl is None else sk <= tl + 1e-6)
        else:
            info.update(skew_mm=None, skew_tol_mm=tl, skew_source=src,
                        skew_ok=False, coupled=False,
                        reason=info.get("reason") or "unrouted")
        pairs_out[name] = info
    groups_out = []
    for g in (getattr(routing, "length_groups", ()) if routing else ()):
        members = lengthmatch.group_members(g, set(design.nets), pair_of)
        groups_out.append(lengthmatch._group_row(g, members, res, inv,
                                                 routed))
    skews = [v["skew_mm"] for v in pairs_out.values()
             if v.get("skew_mm") is not None]
    report.update({
        "completion": round(res.completion, 4),
        "routed": len(res.routed_nets),
        "unrouted": sorted(res.failed_nets),
        "pairs_routed": sum(1 for v in pairs_out.values()
                            if v.get("skew_mm") is not None),
        "pairs_coupled": sum(1 for v in pairs_out.values()
                             if v.get("coupled")),
        "max_skew_mm": round(max(skews), 4) if skews else None,
        "skew_failed": sorted(k for k, v in pairs_out.items()
                              if v.get("skew_ok") is False
                              and v.get("skew_mm") is not None),
        "pairs_unrouted": sorted(k for k, v in pairs_out.items()
                                 if v.get("skew_mm") is None),
        "skew_unchecked": sorted(k for k, v in pairs_out.items()
                                 if v.get("skew_ok") is None),
        "pairs": pairs_out,
        "groups": groups_out,
    })
    res.notes.append(
        "route stage: %d of %d pairs routed (%d coupled), max intra-pair "
        "skew %s mm; %d length group(s), %d within tolerance; %d net(s) "
        "unrouted"
        % (report["pairs_routed"], len(inv), report["pairs_coupled"],
           report["max_skew_mm"], len(groups_out),
           sum(1 for g in groups_out if g["ok"]), len(res.failed_nets)))
    layout.routes = res
    layout.stage = "routed"
    layout.provenance["route_stage"] = report
    return report


def _route_gate(res, ctx, layout, grid, rules, pairs: dict, first: set,
                max_rounds: int = 50) -> dict:
    """Take up the copper of nets the geometric check finds in breach.

    The less critical net of the two goes (not in ``first`` before in it; then
    the later routed); a pair half takes its partner with it; against a pad,
    the track's own net goes.  Repeats until the check is clean.
    """
    from bdgen.layout import copper
    mate = {}
    for p, n in pairs.values():
        mate[p], mate[n] = n, p
    found0 = None
    removed = []
    removed_vias = []
    order = {n: i for i, n in enumerate(res.routed_nets)}
    for _ in range(max_rounds):
        found = copper.check(res, ctx, layout, grid, rules)
        if found0 is None:
            found0 = found
        if not found:
            break
        drop = set()
        lone = set()            # stitch / plane vias: no routed net to take up
        for f in found:
            a, b = f["nets"]
            ta, tb = f["items"]
            kb = tb[0] if tb else "pad"
            if kb == "pad" or b not in order:
                cand, tag = a, ta
            elif a not in order:
                cand, tag = b, tb
            else:
                cand = max((a, b), key=lambda n: (n not in first,
                                                  order.get(n, -1)))
                tag = ta if cand == a else tb
            if cand in order:
                drop.add(cand)
                if cand in mate:
                    drop.add(mate[cand])
            elif tag and tag[0] == "via":
                lone.add(tag[1])
        if lone:
            gone = [res.vias[i] for i in sorted(lone)]
            res.vias = [v for i, v in enumerate(res.vias) if i not in lone]
            removed_vias.extend("%s via at (%.2f, %.2f)" % (v.kind, v.x, v.y)
                                for v in gone)
        if not drop and not lone:
            break
        for n in sorted(drop):
            res.segments = [s for s in res.segments if s.net != n]
            res.vias = [v for v in res.vias if v.net != n]
            res.net_length.pop(n, None)
            res.net_vias.pop(n, None)
            if n in res.routed_nets:
                res.routed_nets.remove(n)
                if n not in res.failed_nets:
                    res.failed_nets.append(n)
                removed.append(n)
    remaining = copper.check(res, ctx, layout, grid, rules) \
        if (removed or removed_vias) else (found0 or [])
    if removed or removed_vias:
        res.notes.append("route gate: %d finding(s) on the stage's own copper; "
                         "took up %s" % (len(found0), ", ".join(
                             removed + removed_vias)))
    return {"found": len(found0 or []), "removed_nets": removed,
            "removed_vias": removed_vias,
            "remaining": len(remaining),
            "findings": (found0 or [])[:20]}


def _refresh_metrics(ctx, layout, weights=None) -> None:
    """Recompute ``layout.metrics`` after anything moves a part.

    Metrics are written by whichever stage last touched the placement, and every
    stage after legalisation was moving parts without refreshing them. The
    overlap rescue moved U13 by 6.85 mm and took real overlap from 3.2314 mm2 to
    exactly zero, and ``layout.metrics["overlap_mm2"]`` went on reporting
    3.231438 -- so the placement was legal and the number said it was not.

    Which is the failure this whole project keeps producing in different
    costumes: a reported quantity that no longer describes the thing it names.
    Anything that moves a part calls this.
    """
    from bdgen.layout import cost as _K
    st = _K.PlacementState(ctx, layout)
    layout.metrics = _K.evaluate(st, layout.board, weights=weights)


def _tag_clusters(layout: Layout, part) -> None:
    for ref, cid in part.membership.items():
        p = layout.placements.get(ref)
        if p is not None:
            p.cluster = cid


def _finish(layout, per_stage, t0, ctx, graph, part) -> tuple:
    try:
        layout.provenance["utilisation_report"] = utilisation_report(ctx, layout)
    except Exception:
        pass
    # Block cohesion is reported on every run whether or not a floorplan ran,
    # and that is the point: the defect this measurement exists to catch was
    # invisible for the whole life of the project because nothing printed it.
    # docs/RETROSPECTIVE.md's first recommendation is to define the acceptance
    # measures on day one and print them every run; this is one of them, and it
    # has to be measurable on the *un*-floorplanned flow or the comparison
    # cannot be made.
    try:
        if layout.placements and ctx.design.metadata.get(fp_mod.BLOCKS_KEY):
            layout.provenance["block_cohesion"] = fp_mod.cohesion_report(
                ctx, layout)
    except Exception as exc:
        layout.provenance["block_cohesion_error"] = "%s: %s" % (
            type(exc).__name__, exc)
    layout.provenance["stage_seconds"] = per_stage
    layout.provenance["total_seconds"] = round(time.time() - t0, 2)
    return layout, ctx, graph, part


# --------------------------------------------------------------------------
# Handing a layout to the board emitter
# --------------------------------------------------------------------------

def to_placement(layout: Layout, origin_mm=None) -> dict:
    """``{ref: (x, y, rotation)}`` for :func:`bdgen.backends.kicad_pcb.build_pcb`.

    Converts from the placer's **board-relative** coordinates -- origin at the
    outline's top-left corner -- to the emitter's page coordinates, by adding
    ``kicad_pcb.BOARD_ORIGIN_MM``.

    That translation is the whole reason this function exists rather than
    callers reading ``layout.placements`` directly.  A uniform offset changes
    neither wirelength nor courtyard overlap, so the placer's own metrics
    cannot see it: the first symptom was KiCad reporting 77
    ``copper_edge_clearance`` violations on a layout the placer scored at zero
    overlap and zero outside-board area, because the whole board had been
    emitted 25 mm off its own outline.

    Bottom-side placements used to raise here, because the emitter could not
    express one and silently emitting them on the front would have put copper
    where the router had not reserved it.  Since D-088 the emitter can
    (``_place_footprint(side=...)``), so the side travels with the position
    as a fourth field and `write_pcb` mirrors the footprint.
    """
    if origin_mm is None:
        from bdgen.backends.kicad_pcb import BOARD_ORIGIN_MM
        origin_mm = BOARD_ORIGIN_MM
    ox, oy = origin_mm
    out = {}
    for ref, p in layout.placements.items():
        out[ref] = (round(p.x + ox, 4), round(p.y + oy, 4), p.rotation,
                    p.side)
    return out


def utilisation_report(ctx, layout: Layout) -> dict:
    """Is the board being used, and if not, how much smaller could it be?

    Spreading components over the available board is an objective in its own
    right -- it eases routing, thermals and assembly -- but only up to the point
    where the board is bigger than the design needs. Past that, spreading is
    lengthening every trace to fill space that should not have been paid for.

    So rather than assume the outline is correct, this reports both: how much of
    the board the placement actually occupies, and the smallest outline that
    would still hold it. A design whose parts use 40% of the outline is either
    under-spread or over-sized, and which one it is is a decision for whoever
    owns the mechanical envelope -- not for the placer to silently assume.
    """
    from bdgen.layout import cost as _K
    st = _K.PlacementState(ctx, layout)
    x0, y0, x1, y1 = st.courtyard_boxes()
    used_w = float(x1.max() - x0.min())
    used_h = float(y1.max() - y0.min())
    board = layout.board
    m = board.margin_mm
    return {
        "board_mm": [board.width_mm, board.height_mm],
        "occupied_mm": [round(used_w, 2), round(used_h, 2)],
        "occupied_fraction": round(
            (used_w * used_h) / max(board.usable.area, 1e-9), 4),
        "courtyard_utilisation": round(ctx.utilisation(), 4),
        "smallest_outline_mm": [round(used_w + 2 * m, 1),
                                round(used_h + 2 * m, 1)],
        "area_saving_pct": round(
            100.0 * (1.0 - ((used_w + 2 * m) * (used_h + 2 * m))
                     / max(board.area, 1e-9)), 1),
    }


def summary(layout: Layout) -> dict:
    """A flat, printable digest of the whole run."""
    prov = layout.provenance
    lz = prov.get("legalize", {})
    seed_m = prov.get("seed_metrics", {})
    glob_m = prov.get("global_metrics", {})
    return {
        "design": layout.design_name,
        "stage": layout.stage,
        "board_mm": "%.0f x %.0f" % (layout.board.width_mm,
                                     layout.board.height_mm),
        "utilisation": prov.get("utilisation"),
        "placed": len(layout.placements),
        "clusters": prov.get("cluster", {}).get("clusters"),
        "cluster_algorithm": prov.get("cluster", {}).get("algorithm"),
        "association_score": prov.get("cluster", {}).get("association_score"),
        "hpwl_seed_mm": round(seed_m.get("hpwl_mm", 0.0), 1),
        "hpwl_global_mm": round(glob_m.get("hpwl_mm", 0.0), 1),
        "hpwl_mm": round(layout.metrics.get("hpwl_mm", 0.0), 1),
        "net_separation": round(layout.metrics.get("net_separation", 0.0), 2),
        "overlap_mm2": round(layout.metrics.get("overlap_mm2", 0.0), 3),
        "outside_mm2": round(layout.metrics.get("outside_mm2", 0.0), 3),
        "floorplan_blocks": prov.get("floorplan", {}).get("blocks", 0),
        "floorplan_unassigned": prov.get("floorplan", {}).get(
            "unassigned_parts", 0),
        "region_outliers": layout.metrics.get("region_outliers"),
        "worst_block_radius_mm": max(
            (r["mean_radius_mm"] for r in prov.get("block_cohesion", ())),
            default=None),
        "legalize_rescued": len(lz.get("rescued", ())),
        "still_overlapping": list(lz.get("still_overlapping", ())),
        "infeasible": [f for f in prov.get("feasibility", [])
                       if f.get("kind") == "infeasible"],
        "constraints_repaired": len(
            prov.get("constraint_enforce", {}).get("moved", ())),
        "parts_repositioned": len(
            prov.get("constraint_parts", {}).get("moved", ())),
        "estimated_footprints": prov.get("estimated_footprints", []),
        "missing_pads": prov.get("missing_pads", []),
        **_route_summary(prov.get("route_stage")),
        "seconds": prov.get("total_seconds"),
        "stage_seconds": prov.get("stage_seconds", {}),
    }


def _route_summary(rs) -> dict:
    """The route stage's headline figures, flat, for :func:`summary`."""
    if not rs:
        return {}
    return {
        "route_completion": rs.get("completion"),
        "pairs_routed": rs.get("pairs_routed"),
        "pairs_coupled": rs.get("pairs_coupled"),
        "pairs_declared": rs.get("pairs_declared"),
        "max_intra_pair_skew_mm": rs.get("max_skew_mm"),
        "skew_failed": rs.get("skew_failed", []),
        "skew_unchecked": rs.get("skew_unchecked", []),
        "pairs_unrouted": rs.get("pairs_unrouted", []),
        "length_groups": [
            {"name": g["name"], "spread_mm": g["spread_mm"],
             "tolerance_mm": g["tolerance_mm"], "ok": g["ok"],
             "unrouted": g["unrouted"]} for g in rs.get("groups", [])],
        "unrouted_nets": rs.get("unrouted", []),
        "route_gate_removed": rs.get("gate", {}).get("removed_nets", []),
        "route_gate_remaining": rs.get("gate", {}).get("remaining"),
    }


def place_and_route_requiring(design, board=None, *, required_nets=(),
                              seeds=(0, 1, 2, 3, 4), stack=None,
                              route_kwargs=None, **run_kwargs) -> dict:
    """Place and route, retrying placement seeds until ``required_nets`` all
    route -- or reporting honestly that none of the attempts managed it.

    This exists because "give the important nets a higher priority tier" is
    not the same fix as "make sure they always route", and conflating the two
    cost real time on this board. JTAG's own TCK-vs-TMS eviction was a
    priority bug and ranking fixed it; but JTAG_TDI failing on seed 0 traced
    to "no path to J14.123" against ETH_REFCLK_OE/FTDI_VBUS_SENSE/MUSB_DM --
    nets with no JTAG relationship at all. No amount of ranking *among JTAG
    signals* touches a corridor that a completely different net legitimately
    occupies first. That is a genuine placement-dependent capacity limit, not
    a bug, and D-026 already named the underlying cause: this router has no
    congestion history, so it cannot negotiate a contested resource across
    unrelated net groups -- it can only take a slot or fail.

    Picking "whichever seed happens to work" by hand is not a fix either --
    it is exactly how JTAG_TDI's failure went unnoticed for a full session:
    seed 0 routed all five TAP nets right after the priority fix, and an
    *unrelated* change (correcting GND's net class) silently flipped it back
    without anyone re-checking. This function makes the check systematic
    instead of incidental: it tries seeds in order and returns the first
    placement where every required net actually routes, so the guarantee is
    re-verified every time this design is built rather than trusted from a
    stale manual run.

    Returns a dict: ``layout``, ``ctx``, ``graph``, ``part``, ``route``,
    ``seed``, ``satisfied`` (bool), and ``attempts`` (per-seed summary, so a
    caller can see what every attempt actually did rather than only the one
    that won).
    """
    from bdgen.layout import route as route_mod

    if stack is None:
        raise ValueError("place_and_route_requiring needs a stack to route "
                         "against -- pass the design's own stackup()")
    route_kwargs = route_kwargs or {}
    attempts = []
    best = None
    best_key = None
    for seed in seeds:
        layout, ctx, graph, part = run(design, board, seed=seed,
                                       **run_kwargs)
        res = route_mod.route(ctx, layout, stack, **route_kwargs)
        missing = [n for n in required_nets if n not in res.routed_nets]
        record = {"seed": seed, "completion": round(res.completion, 4),
                  "missing_required": missing}
        attempts.append(record)
        candidate = {"layout": layout, "ctx": ctx, "graph": graph,
                    "part": part, "route": res, "seed": seed,
                    "satisfied": not missing, "attempts": attempts}
        if not missing:
            return candidate
        # Rank a non-satisfying fallback by how few required nets it is
        # missing first, completion only as a tie-break. Raw completion is
        # the wrong metric here: a placement with higher overall completion
        # but *more* missing required nets is a worse answer to "did the
        # nets I actually asked about route", which is the one thing this
        # function exists to guarantee.
        key = (len(missing), -res.completion)
        if best is None or key < best_key:
            best, best_key = candidate, key
    best["attempts"] = attempts
    return best
