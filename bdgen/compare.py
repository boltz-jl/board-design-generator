"""Compare a generated board against the specs of the board it replaces.

"Equal or better" is a claim that has to be checked axis by axis, not asserted.
This walks the headline specifications and reports each as better, equal or
worse, so a regression hides nowhere.

The framework holds only the verdict logic.  The baseline (the published specs
of the board being replaced) and the function that reads the same quantities
back out of a design both belong to the design.  A design module that supports
``bdgen compare`` declares::

    COMPARE_BASELINE = {key: (reference_value, "higher" | "equal", label), ...}
    COMPARE_BASELINE_NAME = "the board being replaced"
    def compare_measure(design, lib) -> dict: ...  # {key: value}
"""
from __future__ import annotations


def compare(design, lib, baseline: dict, measure) -> dict:
    """Each ``baseline`` axis against what ``measure(design, lib)`` reads."""
    if not baseline:
        raise ValueError("compare needs a baseline: the design module "
                         "declares COMPARE_BASELINE")
    got = measure(design, lib)
    rows, worse = [], []
    for key, (ref, direction, label) in baseline.items():
        val = got.get(key, 0)
        if direction == "higher":
            verdict = ("better" if val > ref
                       else "equal" if val == ref else "WORSE")
        else:
            verdict = "equal" if val == ref else (
                "better" if val > ref else "WORSE")
        rows.append({"key": key, "label": label, "reference": ref,
                     "value": val, "verdict": verdict})
        if verdict == "WORSE":
            worse.append(label)
    return {"rows": rows, "regressions": worse,
            "equal_or_better": not worse}


def text(result: dict, title: str = "", reference: str = "REFERENCE") -> str:
    L = []
    if title:
        L.append(title)
        L.append("=" * len(title))
    L.append("%-34s %10s %10s   %s" % ("SPECIFICATION", reference[:10], "THIS",
                                       "VERDICT"))
    L.append("-" * 72)
    mark = {"better": "better  ^", "equal": "equal", "WORSE": "WORSE  <<<"}
    for r in result["rows"]:
        L.append("%-34s %10s %10s   %s"
                 % (r["label"], r["reference"], r["value"],
                    mark[r["verdict"]]))
    L.append("-" * 72)
    if result["equal_or_better"]:
        n = sum(1 for r in result["rows"] if r["verdict"] == "better")
        L.append("Equal or better on every axis; %d improved." % n)
    else:
        L.append("REGRESSIONS: " + ", ".join(result["regressions"]))
    return "\n".join(L)
