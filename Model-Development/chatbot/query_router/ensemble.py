"""The served router: the average of the seed models the gate judges (gate.py rule 6).

One model's scores depend on the generator seed of its synthetic questions (seeds.py): the
same recipe scored 0.840 to 0.889 macro-F1 on the hand-written set across five seeds. The gate
compares recipes on the mean over these seeds, so the chatbot serves their average: each
label's score is the mean of the members' scores. The members share one MiniLM encoder (the
same pinned weights), so a question is embedded once.

Thresholds are tuned again on the averaged scores, on the served seed's validation questions
(data/generated/val.jsonl), with the same function as train.py.

Run after train and seeds; it rewrites models/baseline in place and keeps the single model of
the served seed in models/seeds/13 (the gate's seed mean scores each member alone):
    python -m query_router.train
    python -m query_router.seeds
    python -m query_router.ensemble
    python -m query_router.gate --candidate models/baseline

Running it twice is safe: when models/baseline is already an ensemble it is rebuilt from
models/seeds/.
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import numpy as np

from . import generate, seeds, train
from .guardrails import rule_hits
from .labels import LABELS, OUT_OF_SCOPE
from .metrics import apply_thresholds, score, tune_thresholds

MODEL_DIR = Path("models/baseline")
SERVED_SEED = 13               # generate.py's default seed: the model train.py builds
VAL = Path("data/generated/val.jsonl")
SAME = ("labels", "rules_fingerprint", "encoder", "encoder_revision", "model")


class AveragedRouter:
    """predict_proba = the mean of the members' predict_proba. named_steps is the first
    member's (QueryRouter.unknown_word_share reads its word vocabulary)."""

    def __init__(self, members: list):
        if not members:
            raise ValueError("an ensemble needs at least one member")
        self.members = list(members)

    @property
    def named_steps(self):
        return self.members[0].named_steps

    def predict_proba(self, questions) -> np.ndarray:
        return np.mean([m.predict_proba(questions) for m in self.members], axis=0)


def member_dirs(seeds_dir: Path, extra: list[int]) -> list[Path]:
    return [seeds_dir / str(seed) for seed in [SERVED_SEED, *extra]]


def check_members(metas: list[dict]) -> None:
    """All members must have the same labels, rules, encoder and model type."""
    for key in SAME:
        values = {json.dumps(m.get(key)) for m in metas}
        if len(values) > 1:
            raise ValueError(f"members differ in {key}: {sorted(values)}")


def tune(router: AveragedRouter, val_rows: list[dict]) -> tuple[dict, dict]:
    """Thresholds and validation metrics for the averaged scores, as train.fit_and_score."""
    X, y = train.xy(val_rows)
    rule_mask = np.array([bool(rule_hits(q)) for q in X])
    advice_mask = np.array([r.get("oos_kind") == "advice" for r in val_rows])
    probs = router.predict_proba(X)
    thresholds = tune_thresholds(probs, y, rule_mask=rule_mask,
                                 advice_mask=advice_mask if advice_mask.any() else None)
    pred = apply_thresholds(probs, thresholds)
    oos = LABELS.index(OUT_OF_SCOPE)
    pred[rule_mask, oos] = 1
    metrics = score(y, pred)
    metrics["advice_recall"] = (round(float(pred[advice_mask, oos].mean()), 4)
                                if advice_mask.any() else None)
    return thresholds, metrics


def without_seen(val_rows: list[dict], extra: list[int], seed_data: Path) -> list[dict]:
    """The validation rows no extra seed trained on. Each seed generates its own questions, so
    seed 13's validation set can hold questions that seeds 14-17 trained on; tuning on those
    would set the thresholds on questions the members have seen. Same key as the generator's
    dedup (text, lower case)."""
    seen = set()
    for seed in extra:
        path = seed_data / str(seed) / "train.jsonl"
        if not path.exists():
            raise FileNotFoundError(f"{path} missing: the overlap with seed {seed}'s training "
                                    f"questions cannot be removed (run query_router.seeds)")
        seen |= {r["text"].lower() for r in generate.read_jsonl(path)}
    return [r for r in val_rows if r["text"].lower() not in seen]


def build(model_dir: Path, seeds_dir: Path, extra: list[int], val: Path,
          seed_data: Path = seeds.DATA_DIR) -> dict:
    """Moves the single served-seed model to seeds_dir/13 (first run only), averages it with
    the extra seeds' models and saves the ensemble in model_dir. Thresholds are tuned on the
    validation rows no member trained on (without_seen). Returns the new meta."""
    import joblib
    from .predict import QueryRouter  # pylint: disable=import-outside-toplevel
    meta = json.loads((model_dir / "meta.json").read_text())
    served = seeds_dir / str(SERVED_SEED)
    if "ensemble" not in meta:                       # model_dir holds the single model
        if served.exists():
            shutil.rmtree(served)
        served.mkdir(parents=True)
        for name in ("model.joblib", "meta.json"):
            shutil.copy2(model_dir / name, served / name)
        if (model_dir / "encoder").is_dir():
            shutil.copytree(model_dir / "encoder", served / "encoder")
    dirs = member_dirs(seeds_dir, extra)
    missing = [str(d) for d in dirs if not (d / "meta.json").exists()]
    if missing:
        raise FileNotFoundError(f"missing member models: {missing} (run query_router.seeds)")
    metas = [json.loads((d / "meta.json").read_text()) for d in dirs]
    check_members(metas)
    # The class by its package path, also under `python -m` (where this module is __main__):
    # the pickle must name query_router.ensemble, which the chatbot imports.
    from query_router.ensemble import AveragedRouter as Averaged  # pylint: disable=import-outside-toplevel
    router = Averaged([QueryRouter.load(d).pipe for d in dirs])
    val_rows = generate.read_jsonl(val)
    unseen = without_seen(val_rows, extra, seed_data)
    thresholds, val_metrics = tune(router, unseen)
    single = metas[0]
    out = {**{k: v for k, v in single.items() if k != "ensemble"},
           "thresholds": thresholds, "val_metrics": val_metrics,
           "ensemble": {"members": [SERVED_SEED, *extra],
                        "member_thresholds": {str(s): m["thresholds"]
                                              for s, m in zip([SERVED_SEED, *extra], metas)},
                        "thresholds_tuned_on": str(val),
                        "val_rows_dropped_overlap": len(val_rows) - len(unseen),
                        "note": "mean of the members' scores; mlflow_run_id / model_version "
                                "are the served seed's single model (train.py)"}}
    train.save(router, out, model_dir, encoder=False)
    joblib.load(model_dir / "model.joblib")          # fails here, not in the chatbot
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model-dir", type=Path, default=MODEL_DIR)
    ap.add_argument("--seeds-dir", type=Path, default=seeds.MODELS_DIR)
    ap.add_argument("--val", type=Path, default=VAL)
    a = ap.parse_args(argv)
    meta = build(a.model_dir, a.seeds_dir, seeds.extra_seeds(), a.val)
    m = meta["val_metrics"]
    print(f"ensemble of seeds {meta['ensemble']['members']} -> {a.model_dir}: "
          f"val macro-F1 {m['macro_f1']}, advice recall {m['advice_recall']}")
    print("thresholds:", meta["thresholds"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
