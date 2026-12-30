"""Run independent stages of a design at the same time, each in its own copy, and join the results only when that is safe.

    python -I tools/parallel_stages.py --design DIR [--jobs 3] [--resume] [--quick] [--keep] [--skip GLOB ...]

The harness runs stages one after another. This front end runs every stage whose dependencies have passed together. Each gets
a copy of the design folder beside it (DIR/../.par_<design>_<stage>), so `../bdgen` and other relative paths still work and no
stage sees another's half-written files. A stage's result is taken over only when
  - every file it changed is covered by the stage's `outputs` in stages.toml (an undeclared write fails the stage),
  - no other stage in the same round changed that file, and
  - the design itself did not change under it.
Otherwise the stage fails with the files named, and nothing of it is copied.
A stage that feeds a join point (a stage whose gate runs tools/agent_join.py join and depends on it) is not copied either: its
changes become a change set for that point, so stages feeding one point may change the same file. The join stage then merges them
object by object, checks them against the design contract and refuses conflicts (tools/agent_join.py). The checkpoint, violations and operation log are the
harness's own, so brief, status, repair and --resume work as usual afterwards.
Only the design folder is isolated: a gate that writes outside it is not protected. --skip leaves bulky folders out of the copies.
Exit 0 when every stage has passed.
"""
import argparse
import copy
import fnmatch
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("HARNESS_VAR_BDGEN", str(ROOT))
from bdgen import harness_adapter  # noqa: E402
from harness.checkpoint import (atomic_write_json, compute_status, hash_globs, hdir, load_checkpoint,  # noqa: E402
                                save_checkpoint, sha256_file, stage_inputs, stage_reached)
from harness.graph import load_graph  # noqa: E402
from harness.runner import env_vars, run_stage  # noqa: E402
from harness.violation import make_violation  # noqa: E402

sys.path.insert(0, str(ROOT / "tools"))
import agent_join  # noqa: E402

SKIP = {".harness", ".git", "__pycache__", ".pytest_cache", ".venv", "node_modules"}


def snapshot(design, skip=()):
    out = {}
    for base, dirs, files in os.walk(design):
        rel = Path(base).relative_to(design).as_posix()
        dirs[:] = [d for d in dirs if d not in SKIP and not any(
            fnmatch.fnmatch(d if rel == "." else f"{rel}/{d}", s) for s in skip)]
        for f in files:
            out[f if rel == "." else f"{rel}/{f}"] = sha256_file(Path(base, f))
    return out


def covered(design, stage):
    """Files the stage may write, by its outputs globs (pathlib rules, as the harness matches them)."""
    return {k for k, v in hash_globs(design, stage.outputs).items() if v != "missing"}


def one(design, graph, key, ck, before, vars, quick, skip):
    work = design.parent / f".par_{design.name}_{key}"
    if work.exists():
        shutil.rmtree(work)
    for f in before:
        (work / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(design / f, work / f)
    changes = design / ".harness" / "changes"
    if changes.is_dir():                                # a join stage reads the change sets
        shutil.copytree(changes, work / ".harness" / "changes")
    mine = copy.deepcopy(ck)
    rec, viols = run_stage(work, graph, key, mine, vars=vars, quick=quick)
    after = snapshot(work, skip)
    changed = sorted(f for f in after if before.get(f) != after[f])
    gone = sorted(f for f in before if f not in after)
    return key, work, rec, viols, changed, gone, covered(work, graph.stages[key])


def fail(design, rec, viols, key, id, msg):
    v = make_violation(id, msg, stage=key, criterion="parallel run")
    rel = f".harness/violations/{key}.parallel-run.json"
    atomic_write_json(design / rel, [v])
    rec["status"], rec["route_to"] = "fail", key
    rec["gates"].append({"name": "parallel run", "status": "fail", "exit": 1, "seconds": 0.0, "violations": 1,
                         "violations_file": rel, "tail": msg})


def run(design, *, jobs=3, resume=False, quick=False, keep=False, skip=(), vars=None, log=print):
    design = Path(design).resolve()
    graph = load_graph(design)
    ck = load_checkpoint(design, graph.name)
    ck["design"] = graph.name
    done = set()
    joins = [k for k in agent_join.points(design) if k in graph.stages]
    while True:
        st = compute_status(graph, ck, design)
        if resume:
            done |= {k for k in graph.order if st[k] == "pass"}
        ready = [k for k in graph.order if k not in done and all(st[d] == "pass" for d in graph.stages[k].depends_on)
                 and all(d in done for d in graph.stages[k].depends_on)]
        if not ready:
            break
        before = snapshot(design, skip)
        with ThreadPoolExecutor(max(1, jobs)) as ex:
            res = list(ex.map(lambda k: one(design, graph, k, ck, before, vars, quick, skip), ready))
        feeds = {k: tuple(p for p in joins if k in graph.stages[p].depends_on) for k in ready}
        writers = {}
        for key, _w, _r, _v, changed, gone, _c in res:
            for f in changed + gone:
                writers.setdefault(f, []).append(key)
        now = snapshot(design, skip)
        for key, work, rec, viols, changed, gone, allowed in res:
            for p in (hdir(work) / "violations").glob("*.json") if (hdir(work) / "violations").exists() else ():
                (hdir(design) / "violations").mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, hdir(design) / "violations" / p.name)
            ops = hdir(work) / "ops.jsonl"
            if ops.exists():
                with open(hdir(design) / "ops.jsonl", "a", encoding="utf-8") as f:
                    f.write(ops.read_text(encoding="utf-8"))
            undeclared = [f for f in changed if f not in allowed] + gone
            shared = sorted(f for f in changed + gone if len(writers[f]) > 1
                            and not (feeds[key] and all(feeds[w] == feeds[key] for w in writers[f])))
            moved = sorted(f for f in before if now.get(f) != before[f])
            if undeclared:
                fail(design, rec, viols, key, "parallel.undeclared-write",
                     "wrote or removed files not in its outputs: " + ", ".join(undeclared[:8]))
            elif shared:
                fail(design, rec, viols, key, "parallel.conflict", "another stage changed the same files: " + ", ".join(
                    f"{f} ({', '.join(writers[f])})" for f in shared[:8]))
            elif moved:
                fail(design, rec, viols, key, "parallel.design-changed", "the design changed during the run: " + ", ".join(moved[:8]))
            elif feeds[key] and rec["status"] == "pass":
                read = [f for f in stage_inputs(design, graph.stages[key]) if (design / f).is_file()]
                for p in feeds[key]:
                    agent_join.record_from(str(design), p, key, work, changed + gone + read)
            elif not feeds[key]:
                for f in changed:
                    (design / f).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(work / f, design / f)
            for p in (hdir(work) / "joins").glob("*.json") if (hdir(work) / "joins").exists() else ():
                (hdir(design) / "joins").mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, hdir(design) / "joins" / p.name)
            ck["stages"][key] = rec
            done.add(key)
        for key, work, rec, *_ in res:
            if rec["status"] == "pass":         # inputs as they are after every result of the round is in place
                fresh = stage_inputs(design, graph.stages[key])
                own = set(rec["outputs"])
                diff = [f for f in fresh if fresh[f] != rec["inputs"].get(f) and f not in own]
                if diff:
                    fail(design, rec, [], key, "parallel.stale-input", "another stage of the round changed its inputs: " + ", ".join(diff[:8]))
                rec["inputs"] = fresh
            log(f"STAGE {key}: {rec['status']}")
            for g in rec["gates"]:
                if g["status"] != "pass":
                    log(f"  {g['name']}: {g['status']}: {(g.get('tail') or '').strip()[-300:]}")
            if not keep:
                shutil.rmtree(work, ignore_errors=True)
        ck["stage_reached"] = stage_reached(graph, compute_status(graph, ck, design))
        save_checkpoint(design, ck)
    st = compute_status(graph, ck, design)
    for k in graph.order:
        if k not in done:
            log(f"STAGE {k}: blocked by " + ", ".join(d for d in graph.stages[k].depends_on if st[d] != "pass"))
    save_checkpoint(design, ck)
    return st


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--design", default=".")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the copies for a look afterwards")
    ap.add_argument("--skip", action="append", default=[], metavar="GLOB", help="folder (relative to the design) left out of the copies")
    ap.add_argument("--var", action="append", default=[])
    o = ap.parse_args(argv)
    harness_adapter.register()
    st = run(o.design, jobs=o.jobs, resume=o.resume, quick=o.quick, keep=o.keep, skip=o.skip, vars=env_vars(o.var))
    return 0 if all(v == "pass" for v in st.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
