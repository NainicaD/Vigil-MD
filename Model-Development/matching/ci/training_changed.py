"""Did a push change what the published model is built from? (model-training.yml, train job)

A push to main trains and gates the model every time, but publishes it only when the push changed a
training input below. Why: the train job reads its label and query data from a GitHub cache, which
GitHub deletes after 7 days without use. On a miss, s04 reads the live prod tables again, the features
differ a little, the model files differ, and publish.py (which skips only identical files) would
publish a new version for a push that changed no training input (docs, the scoring scripts). The
matching DAGs take every new version and score every MAUDE row of prod again (about 2 h and up to
about 18 GB of BigQuery). A run started by hand or by the retraining trigger with publish=true
publishes regardless.

Unsure (no "before" commit, or git fails): "changed", so a real model change is never held back.

Usage (from Model-Development/matching/, in the workflow):
    python ci/training_changed.py --before <sha> --after <sha> [--github-output "$GITHUB_OUTPUT"]
"""
from __future__ import annotations

import argparse
import subprocess
import sys

MATCHING = "Model-Development/matching/"
# Files and folders (ending in "/") the train job builds and gates the model from, relative to
# Model-Development/matching/: s03-s06 and s11 with what they import (vigil_model, eval, ci/gate.py,
# ci/publish.py), the gate's rules, the labels, and the library versions.
TRAINING_INPUTS = (
    "scripts/s03_export_label_set.py", "scripts/s04_build_feature_table.py",
    "scripts/s05_build_hand_features.py", "scripts/s06_train_models.py", "scripts/s11_package_final.py",
    "eval/", "vigil_model/", "labels/", "sql/labels/",
    "ci/gate.py", "ci/gate.json", "ci/champion_metrics.json", "ci/publish.py",
    "requirements.txt", "requirements-ml.txt",
)
WORKFLOW = ".github/workflows/model-training.yml"      # trials, data steps, publish rules


def training_inputs(paths: list[str]) -> list[str]:
    """The changed paths (relative to the repository) that are training inputs. Pure function."""
    hits = []
    for path in paths:
        if path == WORKFLOW:
            hits.append(path)
            continue
        if not path.startswith(MATCHING):
            continue
        rel = path[len(MATCHING):]
        if any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in TRAINING_INPUTS):
            hits.append(path)
    return hits


def changed_paths(before: str, after: str, run=subprocess.run) -> list[str] | None:
    """The paths a push changed, or None when they cannot be known (a new branch has no "before";
    a force push can leave it unreachable). The checkout has only the pushed commit, so "before" is
    fetched first (one commit, no history)."""
    if not before or set(before) == {"0"}:
        return None
    fetch = run(["git", "fetch", "--no-tags", "--depth=1", "origin", before], capture_output=True, text=True)
    if fetch.returncode != 0:
        return None
    diff = run(["git", "diff", "--name-only", before, after], capture_output=True, text=True)
    if diff.returncode != 0:
        return None
    return [line for line in diff.stdout.splitlines() if line.strip()]


def decide(paths: list[str] | None) -> tuple[bool, str]:
    """(changed, why). Pure function."""
    if paths is None:
        return True, "the changed files are not known, so the model is published if it passes the gate"
    hits = training_inputs(paths)
    if hits:
        shown = ", ".join(hits[:10]) + (f" and {len(hits) - 10} more" if len(hits) > 10 else "")
        return True, f"training inputs changed: {shown}"
    return False, (f"no training input changed ({len(paths)} other files), so the model is trained and "
                   "gated but not published")


def main(argv=None, run=subprocess.run) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--before", default="", help="github.event.before")
    ap.add_argument("--after", required=True, help="github.sha")
    ap.add_argument("--github-output", help="the $GITHUB_OUTPUT file: gets changed=true|false")
    a = ap.parse_args(argv)
    changed, why = decide(changed_paths(a.before, a.after, run))
    print(why)
    if a.github_output:
        with open(a.github_output, "a", encoding="utf-8") as f:
            f.write(f"changed={'true' if changed else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
