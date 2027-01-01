"""The repair gate, evaluated incrementally.

Every move the constraint repair (:mod:`bdgen.layout.feasibility`) proposes is
accepted only if the layout ruleset reports no new error of any kind. Asked the
plain way, that question re-runs every layout rule over every part: 0.47 s per
candidate on the bundled example (431 parts), most of it building two
``PlacementState`` objects and running warning-only rules whose answer the gate
throws away. A repair that tries fifty moves pays that fifty times.

:class:`IncrementalJudge` answers the same question from the parts that moved.
It keeps, per rule, the error count of every *unit* the rule decomposes into --
a declared constraint, a part, a pair of courtyards -- and on each call
re-evaluates only the units that touch a part whose placement changed since the
last call. Everything else is cached.

How each layout rule is evaluated:

=================== ===========================================================
kind                rules
=================== ===========================================================
warning-only        never yield an error, so never run (``block_region``,
                    ``domain_separation``, ``orientation_consistency``, ...)
position-free       errors do not depend on where any part sits: counted once
                    (``edge_group_fit``, ``footprint_provenance``,
                    ``declared_features_disjoint``, ...)
per constraint      the rule itself, run on one declared constraint at a time
                    (``proximity``, ``matched_distance``, ``region``)
per part            the rule itself, run on a view of the layout holding only
                    the moved parts (``outside_board``, ``keepout``,
                    ``edge_assignment``)
pairs               the overlapping-pair set, updated for moved parts with the
                    rule's own arithmetic (``courtyard_overlap``)
between             the rule's own distance function on a cached state
anything else       run in full on every call (a private layer's rule, say)
=================== ===========================================================

Per-constraint and per-part units run the rule's *own* ``check`` on a narrowed
input rather than a re-implementation, because reimplementing a rule's
measurement is the mistake this project has made most often (see the
``pcb-place-route`` skill, "Never reimplement a rule's measurement"). Where a
rule caps how many errors it reports (``keepout`` at 25 per kind,
``courtyard_overlap`` at 40) the cap is applied to the aggregated count, so the
total is the full rule's.

**It must give the same answer as the full check, and it is not trusted to.**
:meth:`IncrementalJudge.confirm` runs the full ruleset; the repair calls it on
every move the incremental judge would accept, so an acceptance always rests
on the full check. A disagreement is counted in :attr:`stats` and the full
answer wins. The test ``test_incremental_judge_matches_full_check`` compares
the two on random moves.
"""
from __future__ import annotations

import collections
import time
import types

from bdgen.model import Severity

#: Rules that only ever yield warnings (or nothing). The gate counts errors, so
#: running them is pure cost. A rule that raises is reported by the rule engine
#: as a warning too, so skipping these is exact.
WARNING_ONLY = frozenset((
    "layout.block_region", "layout.domain_separation",
    "layout.bottom_side_thru_hole", "layout.fiducial_coverage",
    "layout.courtyard_plausibility", "layout.orientation_consistency",
    "layout.footprint_package", "layout.calibration_stale",
    "layout.support_ownership", "layout.routability",
    "layout.escape_budget",
))

#: Rules whose *errors* do not depend on any part's position: they read the
#: declarations, the footprints or the set of placed refs, none of which a
#: repair changes. Counted once, when the judge is built.
POSITION_FREE = frozenset((
    "layout.edge_groups_opposite", "layout.edge_group_fit",
    "layout.footprint_provenance", "layout.trace_ampacity",
    "layout.can_clears_mechanical", "layout.interface_capacity",
    "layout.declared_features_disjoint", "layout.enclosure_height",
))


def _error_counts(violations) -> collections.Counter:
    return collections.Counter(
        v.rule for v in violations
        if v.severity is Severity.ERROR and v.rule.startswith("layout."))


def full_errors(design, ctx, layout, cons, ruleset) -> collections.Counter:
    """Layout error counts by rule, from the whole ruleset. The reference."""
    rep = ruleset.run(design, {"layout": layout, "layout_ctx": ctx,
                               "constraints": cons})
    return _error_counts(rep.violations)


class FullJudge:
    """The gate as it always was: the whole ruleset on every call.

    Same interface as :class:`IncrementalJudge`, so the repair can use either.
    """

    def __init__(self, design, ctx, layout, cons, ruleset):
        self.design, self.ctx, self.layout, self.cons = design, ctx, layout, cons
        self.ruleset = ruleset
        self.stats = {"calls": 0, "full_runs": 0, "incremental_runs": 0,
                      "disagreements": 0, "seconds": 0.0, "mode": "full"}
        self.baseline = self.errors()

    def errors(self) -> collections.Counter:
        t = time.perf_counter()
        out = full_errors(self.design, self.ctx, self.layout, self.cons,
                          self.ruleset)
        self.stats["full_runs"] += 1
        self.stats["seconds"] += time.perf_counter() - t
        return out

    def worse_than(self, now) -> set:
        return {r for r in now if now[r] > self.baseline.get(r, 0)}

    def __call__(self) -> set:
        self.stats["calls"] += 1
        return self.worse_than(self.errors())

    def confirm(self) -> set:
        """Already the full check."""
        return self()

    def rebaseline(self) -> None:
        self.baseline = self.errors()


class _ConsView:
    """A constraints object with some attributes replaced.

    Lets a rule's own ``check`` run on one constraint, or on the parts that
    moved, without a second implementation of the rule.
    """

    def __init__(self, base, **over):
        self._base = base
        self.__dict__.update(over)

    def __getattr__(self, name):
        return getattr(self._base, name)


def _light_state(ctx):
    """A ``PlacementState`` carrying only what courtyard boxes need.

    The full constructor builds the pad table and the association arrays --
    0.25 s on the example, paid twice per full check. Box arithmetic uses the
    class's own ``courtyard_boxes``, so the numbers are the rules' numbers.
    """
    import numpy as np
    from bdgen.layout import cost as K
    st = K.PlacementState.__new__(K.PlacementState)
    st.ctx = ctx
    st.refs = list(ctx.refs)
    st.n = len(st.refs)
    st.idx = {r: i for i, r in enumerate(st.refs)}
    st.x = np.zeros(st.n)
    st.y = np.zeros(st.n)
    st.rot = np.zeros(st.n, dtype=np.int64)
    st.side = np.zeros(st.n, dtype=np.int64)
    st.locked = np.zeros(st.n, dtype=bool)
    st.cw = np.zeros(st.n)
    st.ch = np.zeros(st.n)
    st.cox = np.zeros(st.n)
    st.coy = np.zeros(st.n)
    for i, ref in enumerate(st.refs):
        k = ctx.keepout[ref]
        st.cw[i], st.ch[i], st.cox[i], st.coy[i] = k.w, k.h, k.cx, k.cy
    st.between = []
    return st


def _load_one(st, p) -> None:
    """``PlacementState.load`` for one placement -- the same expressions."""
    from bdgen.layout.model import BOTTOM
    i = st.idx.get(p.ref)
    if i is None:
        return
    st.x[i] = p.x
    st.y[i] = p.y
    st.rot[i] = int(round((p.rotation % 360.0) / 90.0)) % 4
    st.side[i] = 1 if p.side == BOTTOM else 0
    st.locked[i] = p.locked


def _key(p) -> tuple:
    return (p.x, p.y, p.rotation, p.side)


class IncrementalJudge:
    """The repair gate, re-evaluating only what the moved parts touch.

    Call it like the old ``judge()``: it returns the set of layout rules whose
    error count is above the baseline. :meth:`confirm` gives the full ruleset's
    answer, :meth:`rebaseline` takes the current state as the new baseline.
    """

    def __init__(self, design, ctx, layout, cons, ruleset):
        from bdgen.rules import layout as L
        self.design, self.ctx, self.layout, self.cons = design, ctx, layout, cons
        self.ruleset = ruleset
        self.stats = {"calls": 0, "full_runs": 0, "incremental_runs": 0,
                      "disagreements": 0, "seconds": 0.0,
                      "units_rechecked": 0, "mode": "incremental"}
        self._rctx = {"layout": layout, "layout_ctx": ctx, "constraints": cons}

        self._static = collections.Counter()
        self._fallback = []           # rules run in full every call
        self._handlers = {}           # rule id -> (kind, rule)
        for rule in ruleset.rules:
            rid = rule.id
            # Only the framework's own classes are classified by id: a rule a
            # private layer adds under a layout.* id is run in full.
            known = type(rule).__module__.startswith("bdgen.rules.")
            if known and rid in WARNING_ONLY:
                continue
            if known and rid in POSITION_FREE:
                self._static.update(self._count_fallback(rule))
                continue
            kind = {L.ProximityRule: "proximity",
                    L.MatchedDistanceRule: "matched",
                    L.RegionContainment: "regions",
                    L.BetweenRule: "between",
                    L.EdgeAssignment: "edge",
                    L.OutsideBoard: "outside",
                    L.KeepoutRule: "keepout",
                    L.CourtyardOverlap: "overlap"}.get(type(rule))
            if kind is None:
                self._fallback.append(rule)
            else:
                self._handlers[rid] = (kind, rule)

        self._st = _light_state(ctx)
        self._seen = {}
        self._index_constraints()
        self._safe_prime()
        self.baseline = full_errors(design, ctx, layout, cons, ruleset)
        self.stats["full_runs"] += 1
        mine = self.errors()
        if mine != self.baseline:
            # Should never happen; if it does the full answer is the one used.
            self.stats["disagreements"] += 1
            self._demote_all()

    # -- setup ------------------------------------------------------------
    def _index_constraints(self) -> None:
        """Constraint-to-part index: which units each ref can affect."""
        cons = self.cons
        self._units = {}              # kind -> list of (refs, payload)
        self._by_ref = collections.defaultdict(list)  # ref -> [(kind, i)]
        self._assign = {}
        self._members_memo = {}

        def add(kind, refs, payload):
            lst = self._units.setdefault(kind, [])
            lst.append((tuple(refs), payload))
            for r in set(refs):
                self._by_ref[r].append((kind, len(lst) - 1))

        if cons is None:
            return
        if "proximity" in self._kinds():
            for pr in getattr(cons, "proximity", ()):
                add("proximity", (pr.a, pr.b), pr)
        if "matched" in self._kinds():
            for md in getattr(cons, "matched", ()):
                add("matched", [r for p in md.pairs for r in p], md)
        if "regions" in self._kinds():
            for reg in getattr(cons, "regions", ()):
                add("regions", list(reg.refs), reg)
        if "between" in self._kinds():
            # One unit per (ref, a, b): the rule looks limits up by that key,
            # so two declarations of the same triple share a limit and must be
            # evaluated together to count the same.
            groups = collections.OrderedDict()
            for bt in getattr(cons, "between", ()):
                groups.setdefault((bt.ref, bt.a, bt.b), []).append(bt)
            self._between_limits = {(bt.ref, bt.a, bt.b): bt
                                    for bt in getattr(cons, "between", ())}
            for key, items in groups.items():
                add("between", key, items)
        if "edge" in self._kinds():
            self._assign = dict(cons.assignments(self.ctx))

    def _kinds(self) -> set:
        return {k for k, _r in self._handlers.values()}

    def _members(self, ctx, group):
        key = id(group)
        got = self._members_memo.get(key)
        if got is None:
            got = self.cons.members(ctx, group)
            self._members_memo[key] = got
        return list(got)

    def _prime(self) -> None:
        """Evaluate every unit once, from scratch."""
        lay = self.layout
        for p in lay.placements.values():
            _load_one(self._st, p)
        self._seen = {r: _key(p) for r, p in lay.placements.items()}
        self._unit_err = {}           # (kind, i) -> error count
        self._ref_err = {}            # (kind, ref) -> Counter(category)
        for kind, units in self._units.items():
            for i in range(len(units)):
                self._unit_err[(kind, i)] = self._eval_unit(kind, i)
        refs = list(lay.placements)
        for rid, (kind, _rule) in self._handlers.items():
            if kind in ("edge", "outside", "keepout"):
                self._eval_refs(kind, refs)
        if any(k == "overlap" for k, _r in self._handlers.values()):
            self._pairs = set()
            x0, y0, x1, y1 = self._st.courtyard_boxes()
            for i in range(self._st.n):
                self._pairs.update(self._overlaps_of(i, x0, y0, x1, y1))

    def _safe_prime(self) -> None:
        try:
            self._prime()
        except Exception:
            self._demote_all()

    def _demote_all(self) -> None:
        """Give up on incremental evaluation: run every rule in full."""
        self._fallback = [r for _k, r in self._handlers.values()] \
            + self._fallback
        self._handlers = {}
        self._units = {}
        self._by_ref = collections.defaultdict(list)

    # -- evaluation primitives --------------------------------------------
    def _count(self, rule, rctx) -> collections.Counter:
        """Errors of one rule run, exceptions handled as ``RuleSet.run`` does
        (errors yielded before the exception count; the exception does not)."""
        out = collections.Counter()
        try:
            for v in rule.check(self.design, rctx) or ():
                if v.severity is Severity.ERROR and v.rule.startswith(
                        "layout."):
                    out[v.rule] += 1
        except Exception:
            raise _RuleRaised(rule.id)
        return out

    def _eval_unit(self, kind, i) -> int:
        refs, payload = self._units[kind][i]
        if kind == "between":
            from bdgen.layout import cost as K
            st = self._st
            K.build_between(st, [(bt.ref, bt.a, bt.b, bt.band())
                                 for bt in payload])
            n = 0
            for ref, a, b, d in K.between_distances(st):
                bt = self._between_limits.get((ref, a, b))
                if bt is None or d <= bt.max_mm:
                    continue
                n += 1
            st.between = []
            return n
        rule = self._rule_of(kind)
        view = _ConsView(self.cons, **{kind: [payload]})
        rctx = dict(self._rctx, constraints=view)
        return sum(self._count(rule, rctx).values())

    def _rule_of(self, kind):
        for k, r in self._handlers.values():
            if k == kind:
                return r
        raise KeyError(kind)

    def _eval_refs(self, kind, refs) -> None:
        """Per-part rules, on a layout view holding only ``refs``."""
        rule = self._rule_of(kind)
        lay = self.layout
        if kind == "edge":
            sub = {r: self._assign[r] for r in refs if r in self._assign}
            view = _ConsView(self.cons, assignments=lambda _c, s=sub: s)
            rctx = dict(self._rctx, constraints=view)
        else:
            sub_lay = types.SimpleNamespace(
                board=lay.board,
                placements={r: lay.placements[r] for r in refs
                            if r in lay.placements})
            view = self.cons
            if self.cons is not None and kind == "outside":
                view = _ConsView(self.cons, members=self._members)
            rctx = dict(self._rctx, layout=sub_lay, constraints=view)
        got = collections.defaultdict(collections.Counter)
        try:
            for v in rule.check(self.design, rctx) or ():
                if v.severity is not Severity.ERROR:
                    continue
                ref = v.refs[0] if v.refs else None
                got[ref][self._category(kind, v)] += 1
        except Exception:
            raise _RuleRaised(rule.id)
        if kind == "keepout":
            lim = rule.LIMIT
            tot = collections.Counter()
            for c in got.values():
                tot.update(c)
            if any(cat[0] != "contain" and n >= lim
                   for cat, n in tot.items()):
                # The rule truncated its own output; per-ref then.
                if len(refs) == 1:
                    raise _RuleRaised(rule.id)
                for r in refs:
                    self._eval_refs(kind, [r])
                return
        for r in refs:
            self._ref_err[(kind, r)] = got.get(r, collections.Counter())

    @staticmethod
    def _category(kind, v):
        if kind != "keepout":
            return ("one",)
        action = (v.fix or {}).get("action")
        if action == "clear_keepout":
            return ("plain",)
        if action == "clear_shield_can":
            return ("can", v.fix.get("can"))
        return ("contain",)

    def _overlaps_of(self, i, x0, y0, x1, y1) -> set:
        """Pairs ``i`` overlaps, with ``cost.overlap_area``'s arithmetic."""
        import numpy as np
        st = self._st
        dx = np.minimum(x1, x1[i]) - np.maximum(x0, x0[i]) + 0.0
        dy = np.minimum(y1, y1[i]) - np.maximum(y0, y0[i]) + 0.0
        hit = (dx > 0.0) & (dy > 0.0) & (st.side == st.side[i])
        hit[i] = False
        return {(min(i, int(j)), max(i, int(j))) for j in np.nonzero(hit)[0]}

    # -- the judge --------------------------------------------------------
    def _changed(self) -> list:
        out = []
        seen = self._seen
        for r, p in self.layout.placements.items():
            k = _key(p)
            if seen.get(r) != k:
                out.append(r)
                seen[r] = k
        return out

    def errors(self) -> collections.Counter:
        """Layout error counts by rule, as the full ruleset would report."""
        t = time.perf_counter()
        try:
            out = self._errors()
        except Exception:
            # A rule raised on a narrowed input (or this module did).
            # Exactness first: every rule in full from now on.
            self._demote_all()
            out = self._errors()
        self.stats["incremental_runs"] += 1
        self.stats["seconds"] += time.perf_counter() - t
        return out

    def _errors(self) -> collections.Counter:
        changed = self._changed()
        lay = self.layout
        if changed:
            for r in changed:
                _load_one(self._st, lay.placements[r])
            todo = set()
            for r in changed:
                todo.update(self._by_ref.get(r, ()))
            for kind, i in todo:
                self._unit_err[(kind, i)] = self._eval_unit(kind, i)
            self.stats["units_rechecked"] += len(todo)
            for kind, _rule in self._handlers.values():
                if kind in ("edge", "outside", "keepout"):
                    self._eval_refs(kind, changed)
            if any(k == "overlap" for k, _r in self._handlers.values()):
                idx = {self._st.idx[r] for r in changed if r in self._st.idx}
                self._pairs = {pr for pr in self._pairs
                               if pr[0] not in idx and pr[1] not in idx}
                x0, y0, x1, y1 = self._st.courtyard_boxes()
                for i in idx:
                    self._pairs.update(self._overlaps_of(i, x0, y0, x1, y1))

        out = collections.Counter(self._static)
        for rid, (kind, rule) in self._handlers.items():
            if kind in self._units:
                n = sum(self._unit_err[(kind, i)]
                        for i in range(len(self._units[kind])))
            elif kind in ("edge", "outside"):
                n = sum(sum(self._ref_err[(kind, r)].values())
                        for r in lay.placements)
            elif kind == "keepout":
                tot = collections.Counter()
                for r in lay.placements:
                    tot.update(self._ref_err[(kind, r)])
                n = 0
                for cat, c in tot.items():
                    n += c if cat[0] == "contain" else min(c, rule.LIMIT)
            elif kind == "overlap":
                n = min(len(self._pairs), 40)
            else:
                n = 0
            if n:
                out[rid] += n
        for rule in self._fallback:
            out.update(self._count_fallback(rule))
        return +out

    def _count_fallback(self, rule) -> collections.Counter:
        out = collections.Counter()
        try:
            for v in rule.check(self.design, self._rctx) or ():
                if v.severity is Severity.ERROR and v.rule.startswith(
                        "layout."):
                    out[v.rule] += 1
        except Exception:
            pass       # RuleSet.run: errors so far count, the raise is a warning
        return out

    def worse_than(self, now) -> set:
        return {r for r in now if now[r] > self.baseline.get(r, 0)}

    def __call__(self) -> set:
        self.stats["calls"] += 1
        return self.worse_than(self.errors())

    def confirm(self) -> set:
        """The full ruleset's verdict on the current state.

        Also checks the incremental counts against it; a disagreement is
        counted, and the incremental caches are rebuilt from scratch.
        """
        t = time.perf_counter()
        full = full_errors(self.design, self.ctx, self.layout, self.cons,
                           self.ruleset)
        self.stats["full_runs"] += 1
        self.stats["seconds"] += time.perf_counter() - t
        if self.errors() != full:
            self.stats["disagreements"] += 1
            self._safe_prime()
        self._last_full = full
        return self.worse_than(full)

    def rebaseline(self) -> None:
        """Take the current state as the baseline, from the full ruleset."""
        full = getattr(self, "_last_full", None)
        if full is None or self._changed_peek():
            self.confirm()
            full = self._last_full
        self.baseline = full
        self._last_full = None

    def _changed_peek(self) -> bool:
        seen = self._seen
        return any(seen.get(r) != _key(p)
                   for r, p in self.layout.placements.items())


class _RuleRaised(Exception):
    pass


def make_judge(design, ctx, layout, cons, ruleset, incremental=True):
    """The gate for the constraint repair, or ``None`` without a ruleset."""
    if ruleset is None or design is None:
        return None
    cls = IncrementalJudge if incremental else FullJudge
    return cls(design, ctx, layout, cons, ruleset)
