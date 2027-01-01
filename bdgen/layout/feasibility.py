"""Can the declared constraints be satisfied at all?

A placer given a contradictory requirement does not report the contradiction.
It minimises a cost that has no zero, and the answer it returns is whatever the
last stage happened to do -- which looks like noise, and gets read as noise.

The example board's ``Y1 -> J7`` is the case that prompted this, and the first thing
the module did was contradict the diagnosis it was built to confirm. That bound
had been called infeasible by hand, on the reasoning that J7's courtyard ends at
x 3.99 while U5 fills x 4.15..14.35, leaving Y1 nothing closer than 10.4 mm.
:func:`best_gap` puts the closest feasible position at **0.48 mm** against a
6 mm bound. The hand analysis had taken U5's position as fixed when U5 is free
to move; it is not infeasible at all.

That distinction is worth more than the original claim. A requirement that
cannot be met needs rewriting; a requirement that can be met and is not is an
optimiser failure, and no amount of rewriting the requirement will fix it. Those
demand opposite responses, and telling them apart by eye had already produced
one wrong answer and several hours chasing seed variance.

So:

* **infeasible** -- no position exists against locked geometry. The requirement
  is wrong, or the fixed geometry it competes with is wrong. Weight tuning
  cannot help. ``U4 -> J2`` at 10 mm is genuinely this: 16.52 mm is the best
  available once the shield cans are enforced and treated as exclusive.
* **tight** -- a position exists with little slack, so legalisation will
  probably take it away.
* **satisfiable but unmet** -- the interesting case, and the one that looks like
  noise. :func:`enforce` exists for it.

Only proximity against locked geometry is decided here, because that is the case
that is both cheap and exact. Matched-distance and between depend on where
*unlocked* parts end up, so deciding them before placement would be a guess, and
a guess is what this module exists to remove.
"""
from __future__ import annotations

import math

#: Lattice step for the position search, in mm. Fine enough that a 0.5 mm
#: shoulder is not missed, coarse enough that the search over a 100 mm board
#: stays trivial.
STEP_MM = 0.5

#: A feasible position with less slack than this is reported as tight rather
#: than silently accepted: legalisation moves parts by more than this routinely.
TIGHT_MM = 1.0

#: Clearance every candidate position must keep from locked courtyards. Matches
#: the legaliser's default, so a position this module calls feasible is one the
#: legaliser would also accept.
CLEARANCE_MM = 0.15


def _gap(a, b) -> float:
    """Edge-to-edge distance between two boxes; 0 when they touch or overlap.

    The same measure ``layout.proximity`` checks. Using anything else here --
    centre-to-centre, for instance -- would have this module contradict the rule
    it exists to serve, which is exactly the class of error it was written after.
    """
    dx = max(a.x0 - b.x1, b.x0 - a.x1, 0.0)
    dy = max(a.y0 - b.y1, b.y0 - a.y1, 0.0)
    return math.hypot(dx, dy)


class _Box:
    __slots__ = ("x0", "y0", "x1", "y1")

    def __init__(self, x0, y0, x1, y1):
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1

    def overlaps(self, o, clear=0.0) -> bool:
        return (min(self.x1, o.x1) - max(self.x0, o.x0) > -clear
                and min(self.y1, o.y1) - max(self.y0, o.y0) > -clear)


def _locked_boxes(ctx, layout, skip=()) -> list:
    out = []
    for ref, p in layout.placements.items():
        if not p.locked or ref in skip:
            continue
        b = ctx.keepout_box(p)
        out.append((ref, _Box(b.x0, b.y0, b.x1, b.y1)))
    return out


def _forbidden_cans(ctx, ref: str) -> list:
    """Shield-can boxes ``ref`` may not sit under, because it is not a member.

    A can is *exclusive*, and that does not follow from part overlap: the can
    itself is not a placed part, and its members are small, so the space under a
    can looks free to any search that only avoids courtyards. It is not -- the
    can is a metal lid soldered over that area, and anything beneath it that does
    not belong there is shorted, shielded from the wrong thing, or in the way of
    the lid.

    Omitting this is what blocked the first working repair. The best position for
    U4 by every other measure sat 37.4 mm2 under ``can_dac_out1``; the move fixed
    two proximity errors, the rule gate correctly rejected it for the keepout it
    introduced, and the search had no way to know it should have looked
    elsewhere. Cheaper to exclude up front than to propose and be refused.
    """
    mech = getattr(ctx, "mechanical", None)
    if mech is None:
        return []
    out = []
    for can in getattr(mech, "cans", ()) or ():
        if not getattr(can, "enforced", False):
            continue
        members = set(can.members or can.refs or ())
        if ref in members:
            continue
        b = can.box
        out.append(_Box(b.x0, b.y0, b.x1, b.y1))
    return out


def _extents(ctx, ref):
    """``[(w, h)]`` for the orientations a part may take: upright and quarter."""
    k = ctx.keepout[ref]
    return [(k.w, k.h), (k.h, k.w)]


def best_gap(ctx, layout, mover: str, anchor: str) -> tuple:
    """Smallest achievable courtyard gap from ``mover`` to ``anchor``.

    Returns ``(gap_mm, position_or_None)``. The anchor must be locked; the mover
    is treated as free and is searched over both orientations on a lattice.

    Positions are rejected if they leave the usable board area or come within
    ``CLEARANCE_MM`` of any *other* locked courtyard, so the number this returns
    is what the placer could achieve against the geometry it may not move --
    not what an empty board would allow.

    Only *locked* parts count as obstacles, and that is a deliberate limit worth
    stating. It makes the answer a genuine lower bound on the achievable gap:
    unlocked parts in the way are the optimiser's problem to solve, not evidence
    that the requirement is impossible. Counting them would have this function
    report ``Y1 -> J7`` as infeasible at 10.4 mm, which is exactly the wrong
    answer -- U5 is free to move, and with it moved the gap is 0.48 mm.
    """
    ap = layout.placements.get(anchor)
    if ap is None:
        return (float("inf"), None)
    ab = ctx.keepout_box(ap)
    anchor_box = _Box(ab.x0, ab.y0, ab.x1, ab.y1)
    others = [b for r, b in _locked_boxes(ctx, layout, skip=(mover,))
              if r != anchor] + _forbidden_cans(ctx, mover)
    u = ctx.board.usable

    best = (float("inf"), None)
    for w, h in _extents(ctx, mover):
        # Search a band around the anchor wide enough to contain any position
        # that could beat the current best. Starting from the anchor and walking
        # outward means the first feasible hit is already near-optimal, but the
        # band is cheap enough to scan whole and be certain.
        pad = max(w, h) + 12.0
        x = anchor_box.x0 - pad
        while x <= anchor_box.x1 + pad:
            y = anchor_box.y0 - pad
            while y <= anchor_box.y1 + pad:
                cand = _Box(x, y, x + w, y + h)
                y += STEP_MM
                if (cand.x0 < u.x0 or cand.y0 < u.y0
                        or cand.x1 > u.x1 or cand.y1 > u.y1):
                    continue
                if cand.overlaps(anchor_box):
                    continue
                if any(cand.overlaps(o, CLEARANCE_MM) for o in others):
                    continue
                g = _gap(cand, anchor_box)
                if g < best[0]:
                    best = (g, (cand.x0, cand.y0, w, h))
            x += STEP_MM
    return best


def check(ctx, layout, cons) -> list:
    """Findings for every proximity constraint that can be decided.

    Each finding is a dict: ``kind`` is ``infeasible`` or ``tight``, ``a``/``b``
    the pair, ``max_mm`` what was declared, ``best_mm`` the closest achievable,
    and ``reason`` a sentence naming what is in the way.
    """
    if cons is None:
        return []
    out = []
    locked = {r for r, p in layout.placements.items() if p.locked}

    for pr in getattr(cons, "proximity", ()):
        a, b = pr.a, pr.b
        if a not in ctx.refs or b not in ctx.refs:
            continue
        a_lock, b_lock = a in locked, b in locked

        if a_lock and b_lock:
            g = _gap(ctx.keepout_box(layout.placements[a]),
                     ctx.keepout_box(layout.placements[b]))
            if g > pr.max_mm:
                out.append(dict(
                    kind="infeasible", a=a, b=b, max_mm=pr.max_mm,
                    best_mm=round(g, 2),
                    reason="both parts are locked %.2f mm apart, so nothing "
                           "downstream can change it" % g))
            continue

        if not (a_lock or b_lock):
            continue                      # undecidable before placement

        mover, anchor = (b, a) if a_lock else (a, b)
        g, pos = best_gap(ctx, layout, mover, anchor)
        if pos is None:
            out.append(dict(
                kind="infeasible", a=a, b=b, max_mm=pr.max_mm,
                best_mm=None, mover=mover, anchor=anchor,
                reason="%s has no position at all inside the board clear of "
                       "locked parts" % mover))
            continue
        if g > pr.max_mm + 1e-9:
            blockers = _blockers(ctx, layout, mover, anchor, g)
            out.append(dict(
                kind="infeasible", a=a, b=b, max_mm=pr.max_mm,
                best_mm=round(g, 2), mover=mover, anchor=anchor,
                blockers=blockers,
                reason="the closest %s can get to %s without overlapping "
                       "locked parts is %.2f mm%s"
                       % (mover, anchor, g,
                          "; blocked by " + ", ".join(blockers)
                          if blockers else "")))
        elif pr.max_mm - g < TIGHT_MM:
            out.append(dict(
                kind="tight", a=a, b=b, max_mm=pr.max_mm,
                best_mm=round(g, 2), mover=mover, anchor=anchor,
                reason="satisfiable only at %.2f mm against a %.2f mm bound, "
                       "so legalisation will probably break it"
                       % (g, pr.max_mm)))
    return out


def _blockers(ctx, layout, mover: str, anchor: str, achieved: float) -> list:
    """Locked parts sitting between ``mover``'s best position and ``anchor``.

    Named rather than counted, because "blocked by U5" is a sentence someone can
    act on and "3 locked parts nearby" is not.
    """
    ap = layout.placements.get(anchor)
    if ap is None:
        return []
    ab = ctx.keepout_box(ap)
    grown = _Box(ab.x0 - achieved - 0.5, ab.y0 - achieved - 0.5,
                 ab.x1 + achieved + 0.5, ab.y1 + achieved + 0.5)
    out = []
    for ref, b in _locked_boxes(ctx, layout, skip=(mover, anchor)):
        if b.overlaps(grown):
            out.append(ref)
    return sorted(out)[:4]


def report(findings) -> str:
    """One line per finding, for a log or a provenance dump."""
    if not findings:
        return "all decidable constraints are satisfiable"
    lines = []
    for f in findings:
        lines.append("%-11s %s-%s declared %.1f mm: %s"
                     % (f["kind"], f["a"], f["b"], f["max_mm"], f["reason"]))
    return "\n".join(lines)

# --------------------------------------------------------------------------
# Constraint-directed repair
# --------------------------------------------------------------------------

def _all_boxes(ctx, layout, skip=()):
    out = []
    for ref, p in layout.placements.items():
        if ref in skip:
            continue
        b = ctx.keepout_box(p)
        out.append((ref, _Box(b.x0, b.y0, b.x1, b.y1), bool(p.locked)))
    return out


def _mech_boxes(ctx) -> list:
    """Bounding boxes of mounting holes and declared keepouts.

    A first version of the repair omitted these, moved one part into a standoff
    and produced three ``layout.keepout`` errors while fixing one proximity
    error. A repair that trades one rule for another is not a repair, and the
    only reliable way to know is to check every rule rather than the metric the
    repair happens to be optimising -- which is what the accept gate below now
    does. These are still listed explicitly, because avoiding a hole is cheaper
    than proposing a move and having it rejected.
    """
    mech = getattr(ctx, "mechanical", None)
    if mech is None:
        return []
    out = []
    got = []
    for name in ("hole_keepouts", "placement_keepouts"):
        a = getattr(mech, name, None)
        try:
            got.extend(list(a() if callable(a) else (a or ())))
        except Exception:
            continue
    for k in got:
        b = getattr(k, "box", None) or getattr(k, "bbox", None)
        if b is None:
            continue
        try:
            out.append(_Box(b.x0, b.y0, b.x1, b.y1))
        except AttributeError:
            continue
    return out


def _lattice(start: float, stop: float) -> list:
    """The values ``x = start; while x <= stop: ...; x += STEP_MM`` visits.

    Built by the same repeated addition, so a vectorised search over these
    positions tests exactly the floats the loop it replaced tested.
    """
    out = []
    x = start
    while x <= stop:
        out.append(x)
        x += STEP_MM
    return out


def _free_spot(ctx, layout, ref, obstacles, near=None, limit=None):
    """Nearest position for ``ref`` clear of ``obstacles``.

    ``near`` is a box to stay close to; without it the part's current position
    is the reference, so a displaced part moves as little as possible. A
    displaced part must not land under a shield can it does not belong to
    either (see :func:`_forbidden_cans`), so those are added to the obstacles.

    This was a Python loop testing each lattice position against every
    obstacle in turn, and it was where the constraint stage spent its time:
    188 of 200 s on the bundled example (seed 0), 250 million box tests, far
    more than the rule gate. It is now the same search in numpy -- the same
    lattice floats (:func:`_lattice`), the same comparisons, and the winner
    picked with the same ``math.hypot`` and the same first-strictly-smaller
    tie rule -- so it returns the identical position, which
    ``test_free_spot_matches_the_reference_loop`` checks.
    """
    import numpy as np
    u = ctx.board.usable
    obstacles = list(obstacles) + _forbidden_cans(ctx, ref)
    cur = ctx.keepout_box(layout.placements[ref])
    target = near if near is not None else _Box(cur.x0, cur.y0, cur.x1, cur.y1)
    obs = (np.array([(o.x0, o.y0, o.x1, o.y1) for o in obstacles], dtype=float)
           if obstacles else np.zeros((0, 4)))
    best = (float("inf"), None)
    for w, h in _extents(ctx, ref):
        pad = (limit if limit is not None else max(w, h) + 18.0) + max(w, h)
        xs = np.array(_lattice(target.x0 - pad, target.x1 + pad), dtype=float)
        ys = np.array(_lattice(target.y0 - pad, target.y1 + pad), dtype=float)
        if not len(xs) or not len(ys):
            continue
        x1s = xs + w
        y1s = ys + h
        okx = ~((xs < u.x0) | (x1s > u.x1))
        oky = ~((ys < u.y0) | (y1s > u.y1))
        valid = okx[:, None] & oky[None, :]
        if len(obs):
            # `_Box.overlaps` is separable: the x test depends only on the
            # column and the obstacle, the y test only on the row. A position
            # is blocked when one obstacle fails both, which is a boolean
            # matrix product.
            ovx = (np.minimum(x1s[:, None], obs[None, :, 2])
                   - np.maximum(xs[:, None], obs[None, :, 0])) > -CLEARANCE_MM
            ovy = (np.minimum(y1s[:, None], obs[None, :, 3])
                   - np.maximum(ys[:, None], obs[None, :, 1])) > -CLEARANCE_MM
            blocked = (ovx.astype(np.float32) @ ovy.T.astype(np.float32)) > 0.5
            valid &= ~blocked
        if not valid.any():
            continue
        dx = np.maximum(np.maximum(xs - target.x1, target.x0 - x1s), 0.0)
        dy = np.maximum(np.maximum(ys - target.y1, target.y0 - y1s), 0.0)
        g = np.hypot(dx[:, None], dy[None, :])
        g = np.where(valid, g, np.inf)
        # numpy's hypot may differ from math.hypot in the last bit, so the
        # decision is made with math.hypot over every position within a
        # nanometre of the numpy minimum, in the loop's order.
        cut = min(float(g.min()), best[0]) + 1e-9
        ii, jj = np.nonzero(g <= cut)
        for i, j in zip(ii.tolist(), jj.tolist()):
            x, y = float(xs[i]), float(ys[j])
            d = _gap(_Box(x, y, x + w, y + h), target)
            if d < best[0]:
                best = (d, (x, y, w, h))
    return best


def _parent_box(ctx, layout, ref: str):
    """The courtyard box of the part ``ref`` serves, if it serves one.

    A displaced part goes to the nearest hole in the board unless something
    says otherwise, and for an aux part that is precisely what
    ``legalize._pull_to_parents`` exists to undo. The constraint stage was
    undoing it wholesale: an accepted repair may displace up to 40 parts, and
    three accepted moves took the board's median aux-to-parent distance from
    4.99 mm to 9.86 mm and its p90 from 11.93 mm to 49.56 mm. L1 -- the 1 uH
    inductor carrying the 1.05 V buck's switching loop -- ended 50 mm from the
    regulator it belongs to.

    ``ctx.ownership`` already holds the pairs; nothing was reading them here.
    """
    pairs = getattr(ctx, "ownership", None)
    if not pairs:
        return None
    index = getattr(ctx, "_parent_ref_index", None)
    if index is None:
        index = {}
        for a, b in pairs:
            index.setdefault(a, b)
        ctx._parent_ref_index = index
    parent = index.get(ref)
    if parent is None:
        return None
    p = layout.placements.get(parent)
    return None if p is None else ctx.keepout_box(p)


def _children_of(ctx, ref: str) -> list:
    """Parts that serve ``ref`` -- its decoupling, its set resistors, its
    inductor.  Built once from ``ctx.ownership`` and cached."""
    index = getattr(ctx, "_child_ref_index", None)
    if index is None:
        index = {}
        for a, b in (getattr(ctx, "ownership", None) or ()):
            index.setdefault(b, []).append(a)
        ctx._child_ref_index = index
    return index.get(ref, [])


def _shares_rail_only(ctx, child: str, parent: str) -> bool:
    """True when every net joining the pair is a declared rail.

    False marks a switching node, a feedback divider or a sense connection --
    a loop whose area matters, rather than a bypass that merely wants to be
    near.
    """
    design = ctx.design
    rails = set(design.rails)
    for name, net in design.nets.items():
        refs = {c.ref for c in net.connections}
        if child not in refs or parent not in refs:
            continue
        if name in rails or net.is_power:
            continue
        if name.upper().startswith("GND"):
            continue
        return False
    return True


def _rehome_children(ctx, layout, ref: str) -> int:
    """Bring ``ref``'s aux parts along after ``ref`` has moved.

    The constraint repair relocates whichever part best satisfies a bound, and
    the parts that best satisfy bounds are the big ones -- which are exactly
    the parts carrying decoupling. On this board a single repair pass moved
    U20 38.6 mm with 26 aux parts attached, U4 65.0 mm with 10, U5 55.9 mm with
    17, and left every one of them where it was. Measured over the stage: the
    board's median aux-to-parent distance went 4.95 -> 9.76 mm and its p90
    11.81 -> 51.81 mm, undoing all of legalisation's association work.

    Moving the group with the part is what a person does -- you move the block,
    not the chip. Each child is offered the closest legal position to its
    parent and takes it only if that is an improvement, so this can lengthen
    nothing. Called before the caller's accept test, so a rejected repair
    reverts these along with everything else.
    """
    kids = _children_of(ctx, ref)
    if not kids:
        return 0
    # Loop-critical children first.  They are competing for the same few
    # positions and there are not enough to go round -- U20 carries 26 aux --
    # so the order is the allocation.  Served first-come, L1 lost: the 1 uH
    # inductor carrying the buck's switching current queued behind 25
    # decoupling capacitors and ended 50 mm from its regulator, which is the
    # one part of that group where the loop area *is* the emission.
    #
    # The distinction is in the netlist, not in a table: a child joined to its
    # parent by a declared rail is decoupling, and a child joined by anything
    # else -- SW_1V05, a feedback node, a sense line -- is in a loop.
    kids = sorted(kids, key=lambda k: (_shares_rail_only(ctx, k, ref), k))
    home = ctx.keepout_box(layout.placements[ref])
    mech = _mech_boxes(ctx)
    # Build the obstacle set once. Calling `_all_boxes` per child rebuilt a
    # courtyard box for every part on the board each time -- O(children x
    # parts) box constructions, which on a 26-aux PMIC is 11,000 of them for
    # one rehome. That alone took the constraint stage from 55.6 s to 171.2 s.
    # The dict is kept current as children move, so the result is unchanged.
    boxes = {r: b for r, b, _lk in _all_boxes(ctx, layout)}
    # Every obstacle on the board is passed, not only those near the parent.
    # Pruning them once took this stage from 171 s to 9.8 s and changed the
    # answer, unexplained, so it was not shipped. A likely reason: the search
    # reaches `max(w, h) + 18 mm` *plus* `max(w, h)` beyond the target box,
    # and a part placed there spans another `w` -- an obstacle-pruning bound
    # smaller than that drops obstacles the search can still hit. The speed
    # now comes from `_free_spot` itself, vectorised with an unchanged answer,
    # so no pruning is needed.
    all_boxes = boxes
    moved = 0
    for kid in kids:
        p = layout.placements.get(kid)
        if p is None or p.locked:
            continue
        cur = _gap(all_boxes.get(kid) or ctx.keepout_box(p), home)
        if cur <= CLEARANCE_MM:
            continue
        obstacles = [b for r, b in all_boxes.items() if r != kid]
        obstacles += mech
        d, pos = _free_spot(ctx, layout, kid, obstacles, near=home)
        if pos is None or d >= cur - 1e-9:
            continue
        _place(ctx, layout, kid, pos)
        all_boxes[kid] = ctx.keepout_box(layout.placements[kid])
        moved += 1
    return moved


def _displace(ctx, layout, ref: str, obstacles):
    """Find somewhere for a displaced part.

    This once preferred a position beside the displaced part's own parent, on
    the reasoning that a victim lands association-blind. Measured against
    `_rehome_children`, that preference bought nothing -- identical L1
    distance, slightly worse median and p90 -- because rehoming the victim's
    *children* already covers the case, and covers the one the preference
    could not: a victim that is itself a root, which is what U20 is. Kept as a
    named seam because three call sites read better for it.
    """
    return _free_spot(ctx, layout, ref, obstacles)


def _placement_for(ctx, layout, ref, pos):
    """The placement a box position stands for, preserving side and lock."""
    from bdgen.layout.model import Placement
    from bdgen.layout.seed import _origin_for
    x0, y0, w, h = pos
    k = ctx.keepout[ref]
    quarter = abs(w - k.w) > abs(w - k.h)
    rot = 90.0 if quarter else 0.0
    cx, cy = x0 + 0.5 * w, y0 + 0.5 * h
    ox, oy = _origin_for(ctx, ref, cx, cy, rot)
    old = layout.placements[ref]
    return Placement(
        ref=ref, x=ox, y=oy, rotation=rot, side=old.side, locked=old.locked,
        note="moved to satisfy a declared constraint")


def _place(ctx, layout, ref, pos):
    """Write a box position back as a placement, preserving the lock flag."""
    layout.placements[ref] = _placement_for(ctx, layout, ref, pos)


def enforce(ctx, layout, cons, max_displace: int = 40,
            design=None, ruleset=None, incremental: bool = True) -> dict:
    """Move parts so violated proximity constraints are met, or report why not.

    This is the piece the legaliser does not have. Legalisation optimises
    non-overlap and carries none of the declared constraints, so it reliably
    undoes what the placer earned -- aux-to-parent 2.72 -> 10.82 mm,
    ``between`` 0.31 -> 12.77 mm.

    Three earlier attempts failed, and the way they failed shaped this one. Two
    were repair passes that nudged parts along a gradient; the third folded the
    constraints into a combined objective, where 299 association pairs outvoted
    a single ``between`` term and made it *worse*. The lesson is that averaging
    a specific requirement into a general cost loses the requirement.

    So this does not use a gradient or a combined cost. For each violated
    constraint it computes the exact best position from the same search
    :func:`best_gap` uses, moves the part there, and displaces whatever movable
    parts were in the way to their own nearest free positions. Every move is
    then accepted only if the board is still legal and no *other* declared
    proximity constraint got worse -- so a repair cannot rob one constraint to
    pay another, which is what the gradient version did.

    ``Y1 -> J7`` is the case it was written for. A feasible position exists at
    0.48 mm against a 6 mm bound; the placer misses it because wirelength pulls
    U5 into that space first and nothing coordinates the two.

    ``incremental`` chooses how the gate is evaluated, not what it decides:
    :class:`bdgen.layout.incremental.IncrementalJudge` re-checks only what the
    moved parts touch, and every move it would accept is confirmed by the
    full ruleset before it stands.
    """
    if cons is None:
        return {"moved": [], "failed": [], "displaced": []}

    def violations():
        out = []
        for pr in getattr(cons, "proximity", ()):
            pa = layout.placements.get(pr.a)
            pb = layout.placements.get(pr.b)
            if pa is None or pb is None:
                continue
            g = _gap(ctx.keepout_box(pa), ctx.keepout_box(pb))
            if g > pr.max_mm + 1e-9:
                out.append((g - pr.max_mm, pr, g))
        out.sort(key=lambda t: -t[0])
        return out

    def score():
        """Total proximity excess, the quantity a repair must not increase."""
        return sum(t[0] for t in violations())

    # The gate. A move is accepted only if it reduces the proximity excess and
    # introduces no new layout-rule error of any kind -- so the repair is judged
    # by the same rules that judge the finished board, not by the one number it
    # is trying to move. Without this, the first version fixed a 22 mm proximity
    # bound by pushing a part into a mounting hole.
    from bdgen.layout.incremental import make_judge
    judge = make_judge(design, ctx, layout, cons, ruleset, incremental)

    moved, failed, displaced = [], [], []
    before = score()

    for _excess, pr, _g in violations():
        pa, pb = layout.placements[pr.a], layout.placements[pr.b]
        if pa.locked and pb.locked:
            failed.append({"a": pr.a, "b": pr.b, "why": "both locked"})
            continue
        mover, anchor = (pr.b, pr.a) if pa.locked else (pr.a, pr.b)
        if layout.placements[mover].locked:
            failed.append({"a": pr.a, "b": pr.b, "why": "mover is locked"})
            continue

        ab = ctx.keepout_box(layout.placements[anchor])
        anchor_box = _Box(ab.x0, ab.y0, ab.x1, ab.y1)
        locked_only = [b for r, b, lk in _all_boxes(ctx, layout,
                                                    skip=(mover, anchor)) if lk]
        g, pos = best_gap(ctx, layout, mover, anchor)
        if pos is None or g > pr.max_mm + 1e-9:
            failed.append({"a": pr.a, "b": pr.b, "why": "infeasible",
                           "best_mm": None if pos is None else round(g, 2)})
            continue

        snapshot = {r: layout.placements[r] for r in layout.placements}
        target = _Box(pos[0], pos[1], pos[0] + pos[2], pos[1] + pos[3])
        # whichever movable parts sit in the target, push them out
        intruders = [r for r, b, lk in _all_boxes(ctx, layout, skip=(mover,))
                     if not lk and b.overlaps(target, CLEARANCE_MM)]
        if len(intruders) > max_displace:
            failed.append({"a": pr.a, "b": pr.b,
                           "why": "%d parts in the way" % len(intruders)})
            continue

        pre_bad = _violated(design, ctx, layout, cons)
        _place(ctx, layout, mover, pos)
        ok = True
        mech = _mech_boxes(ctx)
        for victim in intruders:
            obstacles = [b for r, b, _lk in _all_boxes(ctx, layout,
                                                       skip=(victim,))] + mech
            d, vpos = _displace(ctx, layout, victim, obstacles)
            if vpos is None:
                ok = False
                break
            _place(ctx, layout, victim, vpos)
            displaced.append({"ref": victim, "for": mover,
                              "moved_mm": round(d, 2)})

        after = score()
        broken = _newly_broken(design, ctx, layout, cons, pre_bad)
        worse = judge() if judge is not None else None
        if (ok and after <= before - 1e-9 and not broken
                and judge is not None and not worse):
            worse = judge.confirm()       # an acceptance rests on the full check
        if (not ok or after > before - 1e-9 or broken
                or (worse is not None and worse)):
            for r, p in snapshot.items():
                layout.placements[r] = p
            displaced = [x for x in displaced if x["for"] != mover]
            why = ("no net improvement (%.2f -> %.2f mm excess)"
                   % (before, after))
            if worse:
                why = "would introduce %s" % ", ".join(sorted(worse))
            elif broken and ok:
                why = "would break %s" % ", ".join(broken)
            failed.append({"a": pr.a, "b": pr.b, "why": why})
            continue

        # Accepted -- now bring the groups along.  Deferred to here because
        # rehoming neither changes the proximity excess nor introduces a rule
        # error, so it cannot affect the decision above, and doing it per
        # *attempt* rather than per acceptance cost 4.7x the stage runtime:
        # 41.1 s to 191.9 s, almost all of it spent on moves that were then
        # reverted.
        #
        # A victim can be a parent too, and the parts that get displaced are
        # the ones in the way -- which on this board means the big ones. U20
        # is named by no constraint at all, so it only ever moves as collateral,
        # and it carries 26 aux.
        kid_snap = {r: layout.placements[r] for r in layout.placements}
        _rehome_children(ctx, layout, mover)
        for victim in intruders:
            _rehome_children(ctx, layout, victim)
        if judge is not None and (judge() or judge.confirm()):
            for r, q in kid_snap.items():
                layout.placements[r] = q
        before = after
        moved.append({"ref": mover, "to": anchor, "gap_mm": round(g, 2),
                      "bound_mm": pr.max_mm})

    layout.provenance["constraint_enforce"] = {
        "moved": moved, "failed": failed, "displaced": displaced,
        "excess_mm": round(before, 3),
        "judge": _judge_stats(judge)}
    return {"moved": moved, "failed": failed, "displaced": displaced}

# --------------------------------------------------------------------------
# Per-part enforcement: every constraint one free part appears in, together
# --------------------------------------------------------------------------

#: How many of the proxy's best positions get measured with the real rule
#: functions. Small, because that measurement walks every pad on every shared
#: net and is orders of magnitude dearer than a box comparison.
SHORTLIST = 60

#: Lattice step for the whole-board per-part search, in mm. Coarser than
#: STEP_MM because this search covers the board rather than a band around one
#: anchor, and a part that needs sub-millimetre placement is not the case this
#: is for.
PART_STEP_MM = 1.0


def _pair_gap(ctx, layout, a: str, b: str, box_a=None) -> float:
    """Courtyard gap between two parts, with ``a`` optionally relocated."""
    pa = layout.placements.get(a)
    pb = layout.placements.get(b)
    if pa is None or pb is None:
        return 0.0
    ba = box_a if box_a is not None else ctx.keepout_box(pa)
    bb = ctx.keepout_box(pb)
    return _gap(_Box(ba.x0, ba.y0, ba.x1, ba.y1),
                _Box(bb.x0, bb.y0, bb.x1, bb.y1))


def part_constraints(cons, ref: str) -> dict:
    """The declared proximity and matched constraints ``ref`` appears in."""
    prox = [pr for pr in getattr(cons, "proximity", ())
            if ref in (pr.a, pr.b)]
    matched = [md for md in getattr(cons, "matched", ())
               if any(ref in pair for pair in md.pairs)]
    between = [bt for bt in getattr(cons, "between", ())
               if ref in (bt.ref, bt.a, bt.b)]
    return {"proximity": prox, "matched": matched, "between": between}


def _between_offset(ctx, layout, bt, box=None, ref=None) -> float:
    """Distance from ``bt.ref`` to the ``bt.a``-``bt.b`` segment, in mm.

    Mirrors :func:`bdgen.layout.cost.between_distances` exactly -- courtyard-box
    centres, and ``t`` clamped to ``[min(bias, 0.5), max(bias, 0.5)]``. Written
    out rather than called because that function needs a ``PlacementState``,
    which costs a pass over all 431 parts to build and would make a per-candidate
    score unaffordable.

    Duplicating a formula is the thing that produced two wrong numbers earlier in
    this project, so the duplication is deliberate and narrow: same inputs, same
    arithmetic, same clamp. If ``between_distances`` changes, this has to change
    with it, and the test that keeps them honest is that a placement scored 0
    here reports no ``layout.between`` error.
    """
    def centre(r):
        if r == ref and box is not None:
            return (0.5 * (box.x0 + box.x1), 0.5 * (box.y0 + box.y1))
        p = layout.placements.get(r)
        if p is None:
            return None
        b = ctx.keepout_box(p)
        return (0.5 * (b.x0 + b.x1), 0.5 * (b.y0 + b.y1))

    c = centre(bt.ref)
    ca = centre(bt.a)
    cb = centre(bt.b)
    if c is None or ca is None or cb is None:
        return 0.0
    vx, vy = cb[0] - ca[0], cb[1] - ca[1]
    l2 = vx * vx + vy * vy
    from bdgen.layout.cost import between_band
    band = bt.band() if hasattr(bt, "band") else getattr(bt, "bias", 0.5)
    lo, hi = between_band(band)
    if l2 < 1e-12:
        t = lo
    else:
        t = ((c[0] - ca[0]) * vx + (c[1] - ca[1]) * vy) / l2
        t = min(max(t, lo), hi) if hi > lo else lo
    px, py = ca[0] + t * vx, ca[1] + t * vy
    return math.hypot(px - c[0], py - c[1])


def part_penalty(ctx, layout, cons, ref: str, box=None) -> float:
    """Total declared-constraint violation involving ``ref``, in mm.

    Proximity contributes its excess over the bound. Matched contributes the
    spread of the set above its tolerance, measured against the *minimum* of the
    set rather than its mean -- the same choice the cost model makes, and for the
    same reason: referencing the mean lets a set comply by moving the near part
    away, which is the opposite of what a matched requirement is asking for.
    """
    pc = part_constraints(cons, ref)
    total = 0.0
    for pr in pc["proximity"]:
        other = pr.b if pr.a == ref else pr.a
        total += max(0.0, _pair_gap(ctx, layout, ref, other, box_a=box)
                     - pr.max_mm)
    for md in pc["matched"]:
        ds = []
        for a, b in md.pairs:
            if a == ref:
                ds.append(_pair_gap(ctx, layout, a, b, box_a=box))
            elif b == ref:
                ds.append(_pair_gap(ctx, layout, b, a, box_a=box))
            else:
                ds.append(_pair_gap(ctx, layout, a, b))
        if not ds:
            continue
        floor = min(ds)
        spread = max(d - floor for d in ds)
        total += max(0.0, spread - md.tolerance_mm)
    for bt in pc.get("between", ()):
        total += max(0.0, _between_offset(ctx, layout, bt, box=box, ref=ref)
                     - bt.max_mm)
    total += _contract_excess(ctx, layout, cons, ref, box=box)
    return total


def _contract_excess(ctx, layout, cons, ref, box=None) -> float:
    """Placement-contract excess involving ``ref`` (:mod:`bdgen.layout.contracts`).

    The contracts' own measurement, the one their rules report, with ``ref``
    optionally relocated to ``box`` -- so the proxy and the true penalty agree
    on contracts, unlike the courtyard-gap proxy for matched sets.
    """
    from bdgen.layout import contracts as C
    if not C.items(cons) or ref not in layout.placements:
        return 0.0
    override = None
    if box is not None:
        override = {ref: _placement_for(
            ctx, layout, ref, (box.x0, box.y0, box.x1 - box.x0, box.y1 - box.y0))}
    return C.part_excess(ctx, layout, cons, ref, override=override)


def enforce_part(ctx, layout, cons, ref: str, judge=None,
                 max_displace: int = 40, design=None) -> dict:
    """Move one free part to the position that best serves all its constraints.

    The per-constraint repair in :func:`enforce` fixes one bound at a time, and
    on this board that is not enough: U4 appears in two proximity bounds *and*
    two matched sets, and satisfying either proximity bound alone leaves the
    matched sets as bad as they were. Optimising them separately also lets the
    second move undo the first.

    So the search is over the part's own position, scored by
    :func:`part_penalty` -- every declared constraint it appears in, summed --
    and it covers the board rather than a band, because the best compromise
    position for a part with four constraints is not necessarily near any one of
    its anchors.

    Still gated on the ruleset, and still refuses to displace more than
    ``max_displace`` parts, for the same reasons as :func:`enforce`.
    """
    p = layout.placements.get(ref)
    if p is None or p.locked:
        return {"moved": False, "why": "locked or absent"}

    base = part_penalty(ctx, layout, cons, ref)
    # The proxy alone must not decide there is nothing to fix: it measures a
    # matched set by courtyard gap, and a set can be level by courtyard gap
    # and 1.4 mm apart pad to pad -- which is how U4's matched pair on the
    # bundled example was skipped as "nothing to fix" while the rule failed it.
    if base <= 1e-9 and (design is None or true_penalty(
            design, ctx, layout, cons, ref) <= 1e-9):
        return {"moved": False, "why": "nothing to fix"}

    u = ctx.board.usable
    locked = [b for _r, b in _locked_boxes(ctx, layout, skip=(ref,))]
    forbidden = _forbidden_cans(ctx, ref) + _mech_boxes(ctx)
    obstacles = locked + forbidden

    # Phase 1: the cheap proxy over the whole board, keeping a shortlist. The
    # proxy uses courtyard gaps for everything, which is right for proximity and
    # wrong for matched distance -- so it is used only to decide which positions
    # are worth measuring properly.
    shortlist = []
    for w, h in _extents(ctx, ref):
        x = u.x0
        while x + w <= u.x1:
            y = u.y0
            while y + h <= u.y1:
                cand = _Box(x, y, x + w, y + h)
                y += PART_STEP_MM
                if any(cand.overlaps(o, CLEARANCE_MM) for o in obstacles):
                    continue
                pen = part_penalty(ctx, layout, cons, ref, box=cand)
                shortlist.append((pen, cand.x0, cand.y0, w, h))
            x += PART_STEP_MM
    if not shortlist:
        return {"moved": False, "why": "no legal position", "penalty": base}
    shortlist.sort(key=lambda t: t[0])
    shortlist = shortlist[:SHORTLIST]

    # Phase 2: score the shortlist with the rules' own measures. The true
    # penalty of the current position is the number to beat.
    if design is None:
        return {"moved": False, "why": "no design to measure against"}
    keep = layout.placements[ref]
    base_true = true_penalty(design, ctx, layout, cons, ref)
    best = (base_true, None)
    for _proxy, x0, y0, w, h in shortlist:
        _place(ctx, layout, ref, (x0, y0, w, h))
        t = true_penalty(design, ctx, layout, cons, ref)
        if t < best[0] - 1e-9:
            best = (t, (x0, y0, w, h))
    layout.placements[ref] = keep
    if best[1] is None:
        return {"moved": False, "why": "no better position",
                "penalty_mm": round(base_true, 2)}

    snapshot = {r: layout.placements[r] for r in layout.placements}
    pos = best[1]
    target = _Box(pos[0], pos[1], pos[0] + pos[2], pos[1] + pos[3])
    intruders = [r for r, b, lk in _all_boxes(ctx, layout, skip=(ref,))
                 if not lk and b.overlaps(target, CLEARANCE_MM)]
    if len(intruders) > max_displace:
        return {"moved": False, "why": "%d parts in the way" % len(intruders)}

    pre_bad = _violated(design, ctx, layout, cons)
    _place(ctx, layout, ref, pos)
    for victim in intruders:
        obs = [b for r, b, _lk in _all_boxes(ctx, layout, skip=(victim,))]
        _d, vpos = _displace(ctx, layout, victim, obs)
        if vpos is None:
            for r, q in snapshot.items():
                layout.placements[r] = q
            return {"moved": False, "why": "could not displace %s" % victim,
                    "blockers": [victim]}
        _place(ctx, layout, victim, vpos)

    # A satisfied constraint broken by the displacement is a trade, not a
    # repair, even when the rule's error count stays level -- one proximity
    # error fixed and another made leaves `layout.proximity` at the same
    # count, and a count-only gate would accept it.
    broken = _newly_broken(design, ctx, layout, cons, pre_bad)
    if broken:
        for r, q in snapshot.items():
            layout.placements[r] = q
        return {"moved": False, "why": "would break %s" % ", ".join(broken),
                "blockers": intruders}
    worse = judge() if judge is not None else set()
    if judge is not None and not worse:
        worse = judge.confirm()           # an acceptance rests on the full check
    if worse:
        for r, q in snapshot.items():
            layout.placements[r] = q
        return {"moved": False,
                "why": "would introduce %s" % ", ".join(sorted(worse)),
                "blockers": intruders}

    kid_snap = {r: layout.placements[r] for r in layout.placements}
    _rehome_children(ctx, layout, ref)
    for victim in intruders:
        _rehome_children(ctx, layout, victim)
    if judge is not None and (judge() or judge.confirm()):
        for r, q in kid_snap.items():
            layout.placements[r] = q

    return {"moved": True, "ref": ref, "penalty_mm": round(base_true, 2),
            "after_mm": round(best[0], 2), "displaced": len(intruders)}

def true_penalty(design, ctx, layout, cons, ref: str) -> float:
    """Constraint violation involving ``ref``, measured the way the rules do.

    This exists because :func:`part_penalty` did not, and the difference cost a
    working repair. ``layout.proximity`` measures the **courtyard gap** between
    two parts; ``layout.matched_distance`` measures the **closest pad-to-pad
    distance on a shared net**. They are different quantities, and a search
    scored on the first will happily report a matched set as perfect while the
    rule reports a 4.08 mm spread -- which is exactly what happened: the search
    drove its own penalty from 3.8 mm to 0.0 and the error count did not move.

    Third time this project has made that mistake: a single seed quoted as a
    mean, origin distance reported as a courtyard gap, and now a courtyard gap
    used for a pad-to-pad requirement. The lesson each time is the same, so this
    function does the only thing that actually prevents it -- it calls the rules'
    own measurement functions rather than reimplementing them.

    Costs a temporary mutation of the layout, so it is used to score a shortlist
    rather than a whole lattice. :func:`part_penalty` remains as the cheap proxy
    that produces the shortlist, and is explicitly not trusted for the decision.
    """
    from bdgen.rules import layout as lrules
    pc = part_constraints(cons, ref)
    total = 0.0
    for pr in pc["proximity"]:
        pa = layout.placements.get(pr.a)
        pb = layout.placements.get(pr.b)
        if pa is None or pb is None:
            continue
        g = lrules._box_gap(ctx.keepout_box(pa), ctx.keepout_box(pb))
        total += max(0.0, g - pr.max_mm)
    for md in pc["matched"]:
        ds = []
        for a, b in md.pairs:
            d = lrules._pad_distance(design, ctx, layout, a, b)
            if d is not None:
                ds.append(d)
        if len(ds) < 2:
            continue
        floor = min(ds)
        spread = max(d - floor for d in ds)
        total += max(0.0, spread - md.tolerance_mm)
    for bt in pc.get("between", ()):
        total += max(0.0, _between_offset(ctx, layout, bt) - bt.max_mm)
    total += _contract_excess(ctx, layout, cons, ref)
    return total

def _judge_stats(judge) -> dict:
    """How the gate was evaluated, for the provenance."""
    if judge is None:
        return {"mode": "none"}
    st = dict(judge.stats)
    st["seconds"] = round(st.get("seconds", 0.0), 3)
    return st


def enforce_parts(ctx, layout, cons, design=None, ruleset=None,
                  max_parts: int = 8, joint: bool = True,
                  max_set: int = 3, incremental: bool = True) -> dict:
    """Run :func:`enforce_part` for every free part still in violation.

    Worst first, by the rules' own measure, and re-measured after each move so a
    part fixed as a side effect of another move is not searched again.

    When the single-part move is refused, and ``joint`` is on, the part gets a
    second chance through :func:`enforce_joint`: it and the constrained parts
    in its way (at most ``max_set`` together) are moved as one, scored and
    gated together.

    Capped at ``max_parts`` because each candidate position costs a walk over
    every pad on every shared net, and the interesting cases on a board this
    size number in the handful. The gate itself is no longer what limits it:
    with ``incremental`` (the default) a rejected candidate costs milliseconds,
    and only a move about to be accepted pays for the full ruleset.
    """
    out = {"moved": [], "skipped": [], "joint": []}
    if cons is None or design is None:
        return out

    from bdgen.layout.incremental import make_judge
    judge = make_judge(design, ctx, layout, cons, ruleset, incremental)

    # Every free part named by a proximity or matched constraint.
    involved = set()
    for pr in getattr(cons, "proximity", ()):
        involved.update((pr.a, pr.b))
    for md in getattr(cons, "matched", ()):
        for pair in md.pairs:
            involved.update(pair)
    for bt in getattr(cons, "between", ()):
        involved.update((bt.ref, bt.a, bt.b))
    involved |= _contract_refs(ctx, layout, cons)
    involved = {r for r in involved
                if r in layout.placements and not layout.placements[r].locked}

    for _i in range(max_parts):
        ranked = []
        for ref in sorted(involved):
            pen = true_penalty(design, ctx, layout, cons, ref)
            if pen > 1e-9:
                ranked.append((pen, ref))
        if not ranked:
            break
        ranked.sort(reverse=True)
        _pen, ref = ranked[0]
        res = enforce_part(ctx, layout, cons, ref, judge=judge, design=design)
        if not res.get("moved") and joint and res.get("why") not in _NO_JOINT:
            jres = enforce_joint(ctx, layout, cons, ref, judge=judge,
                                 design=design, max_set=max_set)
            out["joint"].append(jres)
            if jres.get("moved"):
                res = jres
            else:
                res = dict(res, why="%s; joint: %s" % (res.get("why"),
                                                        jres.get("why")))
        if res.get("moved"):
            out["moved"].append({k: v for k, v in res.items()
                                 if k not in ("blockers", "tried")})
            if judge is not None:
                judge.rebaseline()
        else:
            out["skipped"].append({"ref": ref, "why": res.get("why")})
            involved.discard(ref)

    # The closing check: whatever the incremental judge said along the way,
    # the stage ends on the full ruleset's word.
    if judge is not None:
        judge.confirm()
    out["judge"] = _judge_stats(judge)
    layout.provenance["constraint_parts"] = out
    return out


#: Single-move outcomes a joint move cannot change: nothing to fix, nothing
#: allowed to move, or no position that helps even with every movable part
#: out of the way.
_NO_JOINT = ("nothing to fix", "locked or absent", "no better position",
             "no legal position", "no design to measure against")

# --------------------------------------------------------------------------
# Joint moves: a part and the constrained parts in its way, moved together
# --------------------------------------------------------------------------

#: How many of the mover's best positions a joint search tries.
JOINT_TARGETS = 4

#: How many positions it tries for the first blocker at each of those. Deeper
#: blockers take their single best position.
JOINT_ALTS = 3


def _contract_refs(ctx, layout, cons) -> set:
    """Parts a placement contract names, and parts a contract finds over its
    bound now (an envelope's or a height limit's intruders)."""
    from bdgen.layout import contracts as C
    if not C.items(cons):
        return set()
    out = set(C.declared_refs(cons))
    for f in C.findings(C.LayoutView(ctx, layout), cons):
        if f.severity == "error" and f.excess > 0.0:
            out.update(f.refs)
    return out


def _constrained_refs(cons) -> set:
    out = set()
    for pr in getattr(cons, "proximity", ()):
        out.update((pr.a, pr.b))
    for md in getattr(cons, "matched", ()):
        for pair in md.pairs:
            out.update(pair)
    for bt in getattr(cons, "between", ()):
        out.update((bt.ref, bt.a, bt.b))
    from bdgen.layout import contracts as C
    out.update(C.declared_refs(cons))
    return out


def constraint_excess(design, ctx, layout, cons) -> dict:
    """``{(kind, index): excess_mm}`` for every declared constraint.

    Measured the way the rules measure (see :func:`true_penalty`): courtyard
    gap for proximity, closest pad-to-pad on a shared net for matched sets,
    point to segment on courtyard centres for between. Zero means satisfied.
    """
    from bdgen.rules import layout as lrules
    out = {}
    for i, pr in enumerate(getattr(cons, "proximity", ())):
        pa = layout.placements.get(pr.a)
        pb = layout.placements.get(pr.b)
        if pa is None or pb is None:
            continue
        g = lrules._box_gap(ctx.keepout_box(pa), ctx.keepout_box(pb))
        out[("proximity", i)] = max(0.0, g - pr.max_mm)
    for i, md in enumerate(getattr(cons, "matched", ())):
        ds = []
        for a, b in md.pairs:
            d = lrules._pad_distance(design, ctx, layout, a, b)
            if d is not None:
                ds.append(d)
        if len(ds) < 2:
            continue
        out[("matched", i)] = max(0.0, max(ds) - min(ds) - md.tolerance_mm)
    for i, bt in enumerate(getattr(cons, "between", ())):
        out[("between", i)] = max(0.0, _between_offset(ctx, layout, bt)
                                  - bt.max_mm)
    from bdgen.layout import contracts as C
    view = None
    for i, c in enumerate(C.items(cons)):
        view = view or C.LayoutView(ctx, layout)
        out[("contract", i)] = sum(f.excess for f in c.findings(view)
                                   if f.severity == "error")
    return out


def _name(cons, key) -> str:
    kind, i = key
    if kind == "contract":
        from bdgen.layout import contracts as C
        c = C.items(cons)[i]
        label = getattr(c, "name", "") or "/".join(c.declared_refs()[:3]) or \
            getattr(getattr(c, "region", None), "name", "")
        return "%s %s" % (c.rule, label)
    c = getattr(cons, kind)[i]
    if kind == "proximity":
        return "proximity %s-%s" % (c.a, c.b)
    if kind == "between":
        return "between %s on %s-%s" % (c.ref, c.a, c.b)
    return "matched set %s" % ", ".join("%s-%s" % p for p in c.pairs)


def _violated(design, ctx, layout, cons):
    """Keys of the declared constraints violated now, or ``None`` without a
    design to measure matched sets against."""
    if design is None or cons is None:
        return None
    return {k for k, v in constraint_excess(design, ctx, layout, cons).items()
            if v > 1e-9}


def _newly_broken(design, ctx, layout, cons, before) -> list:
    """Names of declared constraints violated now that were not ``before``."""
    if before is None:
        return []
    now = _violated(design, ctx, layout, cons)
    return [_name(cons, k) for k in sorted(now - before)]


def _rank_positions(ctx, layout, cons, ref, design, extra=(), keep=SHORTLIST):
    """``[(true_penalty, distance_mm, pos)]`` for ``ref``, best first.

    The same two phases as :func:`enforce_part` -- the cheap proxy over the
    whole board, then the rules' own measure on a shortlist -- with two
    differences a joint move needs: ``extra`` boxes are obstacles too (the
    positions already promised to the other parts of the move), and ties are
    broken by distance from where the part is now. A blocker that is already
    satisfied has thousands of zero-penalty positions; the nearest is the one
    a person would choose -- move it outward, not across the board.
    """
    u = ctx.board.usable
    locked = [b for _r, b in _locked_boxes(ctx, layout, skip=(ref,))]
    obstacles = locked + _forbidden_cans(ctx, ref) + _mech_boxes(ctx) \
        + list(extra)
    cb = ctx.keepout_box(layout.placements[ref])
    cur = _Box(cb.x0, cb.y0, cb.x1, cb.y1)
    short = []
    for w, h in _extents(ctx, ref):
        x = u.x0
        while x + w <= u.x1:
            y = u.y0
            while y + h <= u.y1:
                cand = _Box(x, y, x + w, y + h)
                y += PART_STEP_MM
                if any(cand.overlaps(o, CLEARANCE_MM) for o in obstacles):
                    continue
                pen = part_penalty(ctx, layout, cons, ref, box=cand)
                short.append((round(pen, 6), _gap(cand, cur),
                              (cand.x0, cand.y0, w, h)))
            x += PART_STEP_MM
    short.sort(key=lambda t: (t[0], t[1]))
    keep_pl = layout.placements[ref]
    out = []
    for _pen, d, pos in short[:keep]:
        _place(ctx, layout, ref, pos)
        out.append((true_penalty(design, ctx, layout, cons, ref), d, pos))
    layout.placements[ref] = keep_pl
    out.sort(key=lambda t: (round(t[0], 6), t[1]))
    return out


def _box_of(pos):
    return _Box(pos[0], pos[1], pos[0] + pos[2], pos[1] + pos[3])


def enforce_joint(ctx, layout, cons, ref: str, judge=None, design=None,
                  max_set: int = 3, max_displace: int = 40) -> dict:
    """Move ``ref`` together with the constrained parts in its way.

    The single-part search refuses a move whenever the part it must displace
    cannot go anywhere without breaking a constraint of its own. The shape is
    always the same: A needs the spot beside anchor C, B sits there, and B
    moved alone (to "the nearest free position", which knows nothing of B's
    constraints) breaks B's own bound. The gate is right to refuse that -- a
    repair that trades one error for another is not a repair -- but the
    constraint is satisfiable: move B outward to its own best legal position
    and A into the space it left.

    So, for each of A's best positions (at most :data:`JOINT_TARGETS`):

    1. the constrained, unlocked parts overlapping it are its blockers; with
       none, the single move already covered this position;
    2. A is placed there, and each blocker searched for over the whole board
       with A's new box (and every box already promised) as an obstacle,
       scored on its own constraints, ties going to the nearest position --
       :data:`JOINT_ALTS` alternatives for the first blocker, the best one for
       any further blocker, and any constrained part a blocker lands on joins
       the set, up to ``max_set`` parts in all;
    3. whatever unconstrained parts remain under the promised boxes are
       displaced as the single move displaces them;
    4. the result is accepted only if **all** of: the declared-constraint
       excess over the whole board fell; no constraint that was satisfied is
       now violated; and the layout ruleset reports no new error of any kind
       (incremental judge, then the full ruleset).

    Returns a dict with ``moved``, the parts moved (``with``), and ``tried``:
    one line per attempt naming what was tried and why it failed, so a refusal
    says which blocker went where and which rule or constraint stopped it.
    """
    p = layout.placements.get(ref)
    if p is None or p.locked:
        return {"moved": False, "ref": ref, "why": "locked or absent"}
    if design is None:
        return {"moved": False, "ref": ref,
                "why": "no design to measure against"}
    base_true = true_penalty(design, ctx, layout, cons, ref)
    if base_true <= 1e-9:
        return {"moved": False, "ref": ref, "why": "nothing to fix"}
    base = constraint_excess(design, ctx, layout, cons)
    base_total = sum(base.values())
    base_bad = {k for k, v in base.items() if v > 1e-9}
    constrained = _constrained_refs(cons)

    targets = [t for t in _rank_positions(ctx, layout, cons, ref, design)
               if t[0] < base_true - 1e-9][:JOINT_TARGETS]
    if not targets:
        return {"moved": False, "ref": ref, "tried": [],
                "why": "no position improves %s even with movable parts "
                       "out of the way" % ref}

    snapshot = {r: layout.placements[r] for r in layout.placements}
    tried = []

    def restore():
        for r, q in snapshot.items():
            layout.placements[r] = q

    def intruders(box, skip):
        return [r for r, b, lk in _all_boxes(ctx, layout, skip=skip)
                if not lk and b.overlaps(box, CLEARANCE_MM)]

    for pen_a, _d, pos_a in targets:
        box_a = _box_of(pos_a)
        where = "%s at (%.1f, %.1f)" % (ref, pos_a[0], pos_a[1])
        blockers = [r for r in intruders(box_a, (ref,)) if r in constrained]
        if not blockers:
            tried.append("%s: no constrained part in the way" % where)
            continue
        if len(blockers) + 1 > max_set:
            tried.append("%s: would move %d constrained parts (%s), limit %d"
                         % (where, len(blockers) + 1, ", ".join(blockers),
                            max_set))
            continue

        _place(ctx, layout, ref, pos_a)
        first = blockers[0]
        alts = _rank_positions(ctx, layout, cons, first, design,
                               extra=[box_a])[:JOINT_ALTS]
        restore()
        if not alts:
            tried.append("%s: %s has no legal position clear of it"
                         % (where, first))
            continue

        for _pen_b, d_b, pos_b in alts:
            restore()
            _place(ctx, layout, ref, pos_a)
            _place(ctx, layout, first, pos_b)
            moved = [ref, first]
            promised = [box_a, _box_of(pos_b)]
            steps = ["%s %.1f mm out to (%.1f, %.1f)"
                     % (first, d_b, pos_b[0], pos_b[1])]
            queue = [r for r in blockers[1:]]
            queue += [r for r in intruders(promised[-1], tuple(moved))
                      if r in constrained and r not in queue]
            why = None
            while queue:
                nxt = queue.pop(0)
                if len(moved) >= max_set:
                    why = "%s would also have to move (limit %d parts)" % (
                        nxt, max_set)
                    break
                ranked = _rank_positions(ctx, layout, cons, nxt, design,
                                         extra=promised)
                if not ranked:
                    why = "%s has no legal position" % nxt
                    break
                _pc, d_c, pos_c = ranked[0]
                _place(ctx, layout, nxt, pos_c)
                moved.append(nxt)
                promised.append(_box_of(pos_c))
                steps.append("%s %.1f mm to (%.1f, %.1f)"
                             % (nxt, d_c, pos_c[0], pos_c[1]))
                queue += [r for r in intruders(promised[-1], tuple(moved))
                          if r in constrained and r not in queue]
            label = "%s with %s" % (where, ", ".join(steps))
            if why is not None:
                tried.append("%s: %s" % (label, why))
                continue

            # The unconstrained parts still under a promised box are
            # displaced exactly as the single move displaces them.
            victims = []
            for box in promised:
                for r in intruders(box, tuple(moved)):
                    if r not in victims:
                        victims.append(r)
            if len(victims) > max_displace:
                tried.append("%s: %d parts in the way" % (label, len(victims)))
                continue
            mech = _mech_boxes(ctx)
            for victim in victims:
                obs = [b for r, b, _lk in _all_boxes(ctx, layout,
                                                     skip=(victim,))] + mech
                _dv, vpos = _displace(ctx, layout, victim, obs)
                if vpos is None:
                    why = "could not displace %s" % victim
                    break
                _place(ctx, layout, victim, vpos)
            if why is not None:
                tried.append("%s: %s" % (label, why))
                continue

            now = constraint_excess(design, ctx, layout, cons)
            total = sum(now.values())
            broken = sorted(k for k, v in now.items()
                            if v > 1e-9 and k not in base_bad)
            if broken:
                tried.append("%s: would break %s" % (
                    label, ", ".join(_name(cons, k) for k in broken)))
                continue
            if total > base_total - 1e-9:
                tried.append("%s: no net improvement (%.2f -> %.2f mm "
                             "excess)" % (label, base_total, total))
                continue
            worse = judge() if judge is not None else set()
            if judge is not None and not worse:
                worse = judge.confirm()
            if worse:
                tried.append("%s: would introduce %s"
                             % (label, ", ".join(sorted(worse))))
                continue

            # Accepted. Bring the groups along, gated again, as the single
            # move does.
            kid_snap = {r: layout.placements[r] for r in layout.placements}
            for r in moved + victims:
                _rehome_children(ctx, layout, r)
            if judge is not None and (judge() or judge.confirm()):
                for r, q in kid_snap.items():
                    layout.placements[r] = q
            return {"moved": True, "ref": ref, "joint": True,
                    "with": moved[1:], "how": label,
                    "penalty_mm": round(base_true, 2),
                    "after_mm": round(true_penalty(design, ctx, layout, cons,
                                                   ref), 2),
                    "excess_mm": [round(base_total, 2), round(total, 2)],
                    "displaced": len(victims), "tried": tried}
        restore()

    restore()
    last = tried[-1] if tried else "no attempt"
    return {"moved": False, "ref": ref, "tried": tried,
            "why": "%d joint attempt(s) refused, last: %s" % (len(tried), last)}


def rescue_overlaps(ctx, layout, max_parts: int = 12) -> dict:
    """Move parts the legaliser reported as ``still_overlapping``.

    The legaliser is honest about its failures -- it reports which refs it could
    not place -- and until now nothing acted on the report. On the example board's
    unconstrained path it rescued 296 parts and gave up on one, leaving
    3.23 mm2 between the locked barrel jack and the rail monitor that wants to
    sit beside it.

    The machinery to fix that already existed in this module and was unreachable:
    stage 5 runs only when a design declares constraints, so a design without a
    requirements file got the legaliser's best effort and nothing more. **A part
    left overlapping is a defect whether or not the design declared
    requirements**, so this runs unconditionally.

    Uses the same obstacle rules as the constraint repair -- locked courtyards,
    exclusive shield cans, mechanical keepouts -- and moves the part the
    *smallest* distance that clears everything, so a rescue does not undo the
    placement it is repairing.
    """
    from bdgen.layout import cost as K
    lz = layout.provenance.get("legalize") or {}
    stuck = [r for r in (lz.get("still_overlapping") or ())
             if r in layout.placements and not layout.placements[r].locked]
    out = {"moved": [], "failed": []}
    if not stuck:
        return out

    for ref in stuck[:max_parts]:
        obstacles = [b for _r, b, _lk in _all_boxes(ctx, layout, skip=(ref,))]
        obstacles += _forbidden_cans(ctx, ref) + _mech_boxes(ctx)
        before = K.overlap_area(K.PlacementState(ctx, layout), 0.0)
        keep = layout.placements[ref]
        # Same rule as the constraint repair: a part with a parent gets
        # rehomed beside it, not merely somewhere legal.
        d, pos = _displace(ctx, layout, ref, obstacles)
        if pos is None:
            out["failed"].append({"ref": ref, "why": "no free position"})
            continue
        _place(ctx, layout, ref, pos)
        _rehome_children(ctx, layout, ref)
        after = K.overlap_area(K.PlacementState(ctx, layout), 0.0)
        if after > before - 1e-9:
            layout.placements[ref] = keep
            out["failed"].append({"ref": ref,
                                  "why": "no improvement (%.4f -> %.4f)"
                                         % (before, after)})
            continue
        out["moved"].append({"ref": ref, "moved_mm": round(d, 2),
                             "overlap_before": round(before, 4),
                             "overlap_after": round(after, 4)})

    # `still_overlapping` names a final state, so make it one.
    #
    # The legaliser records what *it* could not place, which is honest and
    # useful. But once this pass has fixed some of those, the field holds a
    # historical record under a name that reads as a final state -- and
    # `test_placement_is_legal_and_inside_the_board` reads it as the latter,
    # correctly. Both components were right and the field was ambiguous.
    #
    # The legaliser's own record is preserved under a name that says what it is,
    # so nothing is lost and the two questions stay separable: "what did
    # legalisation fail at" and "what is still wrong".
    fixed = {m["ref"] for m in out["moved"]}
    if fixed:
        lz["still_overlapping_after_legalize"] = list(
            lz.get("still_overlapping") or ())
        lz["still_overlapping"] = [r for r in (lz.get("still_overlapping") or ())
                                   if r not in fixed]
    layout.provenance["overlap_rescue"] = out
    return out
