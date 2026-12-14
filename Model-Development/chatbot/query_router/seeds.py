"""Train the router recipe again with the extra data seeds of gate.json ("seeds"), for the gate.

The synthetic questions depend on the generator's seed, and so does the router: the same recipe
scored 0.846 to 0.889 macro-F1 on the hand-written set across four seeds (2026-12-13), a wider
spread than the gate's 0.02 tolerance. The gate therefore compares recipes on the average over
the served model (default seed) and these extra seeds (gate.py rule 6), and the chatbot serves
their average (ensemble.py, run after this).

Each extra seed gets its own questions (data/generated-seeds/<seed>/) and model
(models/seeds/<seed>/). No MLflow run and no registry version: these models are only scored.

Usage (from Model-Development/chatbot/, after query_router.train):
    python -m query_router.seeds
    python -m query_router.ensemble
    python -m query_router.gate --candidate models/baseline --seeds-dir models/seeds
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import generate, train

DATA_DIR = Path("data/generated-seeds")
MODELS_DIR = Path("models/seeds")
RULES_FILE = Path(__file__).resolve().parent / "gate.json"


def extra_seeds(rules_file: Path = RULES_FILE) -> list[int]:
    """The extra data seeds the gate averages over (gate.json "seeds" "extra")."""
    return list(json.loads(rules_file.read_text()).get("seeds", {}).get("extra", []))


def train_seed(seed: int, data_dir: Path, models_dir: Path, recipe: dict) -> Path:
    """Questions and a model for one seed, with generate's default sizes. Returns the model dir."""
    out = data_dir / str(seed)
    generate.main(["--seed", str(seed), "--out-dir", str(out)])
    pipe, meta = train.train(generate.read_jsonl(out / "train.jsonl"),
                             generate.read_jsonl(out / "val.jsonl"),
                             c_grid=recipe["c_grid"], model=recipe["model"])
    meta["data_seed"] = seed
    model_dir = models_dir / str(seed)
    train.save(pipe, meta, model_dir)
    m = meta["val_metrics"]
    print(f"seed {seed}: C={meta['params']['C']}, val macro-F1 {m['macro_f1']} -> {model_dir}")
    return model_dir


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--models-dir", type=Path, default=MODELS_DIR)
    ap.add_argument("--recipe", type=Path, default=train.RECIPE_FILE)
    a = ap.parse_args(argv)
    recipe = train.load_recipe(a.recipe)
    seeds = extra_seeds()
    print(f"recipe {a.recipe.name}: {recipe['model']}, extra seeds {seeds}")
    for seed in seeds:
        train_seed(seed, a.data_dir, a.models_dir, recipe)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
