"""Train the query router's baseline classifier: TF-IDF (words + characters) + logistic regression,
one classifier per label (multi-label).

Model selection: a small grid over the regularisation strength C, scored by macro-F1 on
the validation questions after per-label threshold tuning (metrics.tune_thresholds).
Validation is scored with the guardrail rules applied, as the chatbot will run it.
Character n-grams make it robust to typos and to device names it has never seen.

Output (--out-dir, default models/baseline):
    model.joblib    the fitted pipeline
    meta.json       labels, thresholds, chosen params, validation metrics, data sizes,
                    the guardrail rules fingerprint, and the MLflow run and model version

MLflow (conventions: Model-Development/MLFLOW.md; store: tracking.py): one parent run per
training session in experiment "chatbot/query-router", with one nested run per C.
The parent run holds the required tags, the chosen params, the validation metrics, the
model files, and the model, registered as "chatbot-query-router".
evaluate.py later adds the held-out metrics to the same run.

The command line trains what query_router/recipe.json names (model type and C grid): router B
(minilm_tfidf, MiniLM embeddings + TF-IDF) since 2026-11-29. A MiniLM model also gets its
encoder saved and exported to ONNX (encoder/, embed.py), so it can be served without torch.
train() and train_and_log() called from Python without a model stay TF-IDF + logistic regression.

Usage (from Model-Development/chatbot/):
    python -m query_router.generate
    python -m query_router.train                    # registers a new model version
    python -m query_router.train --alias champion   # and points the alias at it
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from . import tracking
from .generate import OUT_DIR, read_jsonl
from .guardrails import rule_hits, rules_fingerprint
from .labels import LABELS, OUT_OF_SCOPE, to_vector
from .metrics import apply_thresholds, score, tune_thresholds

MODEL_DIR = Path("models/baseline")
C_GRID = (0.5, 1.0, 2.0, 4.0, 8.0)
RECIPE_FILE = Path(__file__).resolve().parent / "recipe.json"


MODEL_TYPES = ("lr", "svm", "nb")    # compare.py compares them on the same features
# Item C: a frozen MiniLM sentence encoder (embed.py) before the same per-label logistic
# regression; "minilm_tfidf" also keeps the TF-IDF features (typos, unseen device names).
EMBEDDING_TYPES = ("minilm", "minilm_tfidf")
# Item C: DistilBERT fine-tuned end to end (finetune.py), one sigmoid output per label.
FINETUNED_TYPES = ("distilbert",)


def build_pipeline(C: float | None = None, word_ngram_max: int = 2, char_ngram_min: int = 3,
                   char_ngram_max: int = 5, min_df: int = 2, class_weight: str | None = "balanced",
                   model: str = "lr", lr: float = 5e-5, epochs: int = 3, seed: int = 0):
    """The defaults are the baseline's settings; tune.py searches the others.

    model: "lr" logistic regression (the baseline), "svm" a linear SVM with calibrated
    probabilities (3-fold), "nb" complement naive Bayes (C is its smoothing alpha). All three
    get the same TF-IDF features, so a comparison changes only the classifier."""
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.linear_model import LogisticRegression
    from sklearn.multiclass import OneVsRestClassifier
    from sklearn.naive_bayes import ComplementNB
    from sklearn.pipeline import FeatureUnion, Pipeline
    from sklearn.svm import LinearSVC
    from sklearn.feature_extraction.text import TfidfVectorizer
    if model not in MODEL_TYPES + EMBEDDING_TYPES + FINETUNED_TYPES:
        raise ValueError(f"model must be one of {MODEL_TYPES + EMBEDDING_TYPES + FINETUNED_TYPES}, "
                         f"got {model!r}")
    if model in FINETUNED_TYPES:       # no TF-IDF, no C: lr, epochs and seed are its settings
        from .finetune import FineTunedClassifier  # pylint: disable=import-outside-toplevel
        return Pipeline([("clf", FineTunedClassifier(lr=lr, epochs=epochs, seed=seed))])
    tfidf = FeatureUnion([
        ("word", TfidfVectorizer(lowercase=True, ngram_range=(1, word_ngram_max), min_df=min_df,
                                 sublinear_tf=True)),
        ("char", TfidfVectorizer(lowercase=True, analyzer="char_wb",
                                 ngram_range=(char_ngram_min, char_ngram_max),
                                 min_df=min_df, sublinear_tf=True)),
    ])
    if model in EMBEDDING_TYPES:
        from .embed import SentenceEmbedder  # pylint: disable=import-outside-toplevel
        features = (SentenceEmbedder() if model == "minilm" else
                    FeatureUnion([("embedding", SentenceEmbedder()), ("tfidf", tfidf)]))
        base = LogisticRegression(C=C, max_iter=4000, class_weight=class_weight)
        return Pipeline([("features", features), ("clf", OneVsRestClassifier(base))])
    features = tfidf
    if model == "lr":
        base = LogisticRegression(C=C, max_iter=2000, class_weight=class_weight)
    elif model == "svm":
        base = CalibratedClassifierCV(LinearSVC(C=C, class_weight=class_weight), cv=3)
    else:
        base = ComplementNB(alpha=C)
    clf = OneVsRestClassifier(base)
    return Pipeline([("features", features), ("clf", clf)])


def xy(rows: list[dict]) -> tuple[list[str], np.ndarray]:
    return [r["text"] for r in rows], np.array([to_vector(r["labels"]) for r in rows])


def _active_mlflow():
    """mlflow when a run is active (main() opens one), else None: train() can be called
    without tracking, e.g. from tests."""
    import mlflow
    return mlflow if mlflow.active_run() else None


def flat_metrics(metrics: dict, prefix: str) -> dict[str, float]:
    """score() output → MLflow metric names: <prefix>_macro_f1, ..., <prefix>_f1_<label>."""
    out = {f"{prefix}_{k}": float(metrics[k]) for k in
           ("macro_f1", "exact_match", "out_of_scope_recall", "false_refusal_rate")}
    if metrics.get("advice_recall") is not None:
        out[f"{prefix}_advice_recall"] = float(metrics["advice_recall"])
    out.update({f"{prefix}_f1_{lbl}": float(v["f1"]) for lbl, v in metrics["per_label"].items()})
    return out


def fit_and_score(params: dict, train_rows: list[dict], val_rows: list[dict]) -> tuple:
    """Fit build_pipeline(**params), tune thresholds on validation and score it with the
    rule backstop applied, as the chatbot runs it. Returns (pipeline, metrics, thresholds)."""
    X_tr, y_tr = xy(train_rows)
    X_va, y_va = xy(val_rows)
    rule_mask = np.array([bool(rule_hits(q)) for q in X_va])
    advice_mask = np.array([r.get("oos_kind") == "advice" for r in val_rows])
    pipe = build_pipeline(**params).fit(X_tr, y_tr)
    probs = pipe.predict_proba(X_va)
    thresholds = tune_thresholds(probs, y_va, rule_mask=rule_mask,
                                 advice_mask=advice_mask if advice_mask.any() else None)
    pred = apply_thresholds(probs, thresholds)
    pred[rule_mask, LABELS.index(OUT_OF_SCOPE)] = 1      # score what the chatbot uses
    metrics = score(y_va, pred)
    oos = LABELS.index(OUT_OF_SCOPE)
    metrics["advice_recall"] = (round(float(pred[advice_mask, oos].mean()), 4)
                                if advice_mask.any() else None)
    return pipe, metrics, thresholds


def load_recipe(path: Path = RECIPE_FILE) -> dict:
    """recipe.json: {"model": "lr" | "minilm_tfidf" | ..., "c_grid": [...]}."""
    recipe = json.loads(Path(path).read_text())
    if recipe["model"] not in ("lr",) + EMBEDDING_TYPES:
        raise ValueError(f"recipe model must be lr or one of {EMBEDDING_TYPES}, "
                         f"got {recipe['model']!r}")
    return {"model": recipe["model"], "c_grid": tuple(float(c) for c in recipe["c_grid"])}


def model_name(model: str) -> str:
    """meta.json "model": tfidf_lr for the TF-IDF baseline, else the type (minilm_tfidf)."""
    return "tfidf_lr" if model == "lr" else model


def train(train_rows: list[dict], val_rows: list[dict], c_grid=C_GRID, model: str = "lr") -> tuple:
    """Fit one pipeline per C, tune thresholds on validation, keep the best by macro-F1.
    Returns (pipeline, meta). Inside an active MLflow run, each C is a nested run."""
    mlflow = _active_mlflow()
    name = model_name(model)
    best = None
    for C in c_grid:
        params = {"C": C} if model == "lr" else {"model": model, "C": C}
        pipe, metrics, thresholds = fit_and_score(params, train_rows, val_rows)
        if mlflow:
            with mlflow.start_run(run_name=f"{name}_C{C}", nested=True):
                mlflow.log_params({"model": name, "C": C})
                mlflow.log_metrics(flat_metrics(metrics, "val"))
        if best is None or metrics["macro_f1"] > best[2]["macro_f1"]:
            best = (pipe, params, metrics, thresholds)
    pipe, params, metrics, thresholds = best
    meta = {"model": name, "labels": list(LABELS), "params": params,
            "rules_fingerprint": rules_fingerprint(),
            "thresholds": thresholds, "val_metrics": metrics,
            "n_train": len(train_rows), "n_val": len(val_rows)}
    if model in EMBEDDING_TYPES:
        from .embed import DEFAULT_MODEL, DEFAULT_REVISION  # pylint: disable=import-outside-toplevel
        meta.update({"encoder": DEFAULT_MODEL, "encoder_revision": DEFAULT_REVISION,
                     "encoder_format": "onnx"})
    return pipe, meta


def save(pipe, meta: dict, out_dir: Path, encoder: bool = True) -> None:
    """model.joblib + meta.json; for a MiniLM model (meta "encoder") also the encoder's weights
    and their ONNX export in out_dir/encoder/. encoder=False rewrites meta.json and model.joblib
    only (e.g. to add the MLflow run id after the encoder was saved)."""
    import joblib
    out_dir.mkdir(parents=True, exist_ok=True)
    if encoder and meta.get("encoder"):
        from . import embed  # pylint: disable=import-outside-toplevel
        from .predict import _steps  # pylint: disable=import-outside-toplevel
        meta["encoder_format"] = "onnx"
        step = next(s for s in _steps(pipe) if isinstance(s, embed.SentenceEmbedder))
        embed.export_onnx(step.save_encoder(out_dir))
    joblib.dump(pipe, out_dir / "model.joblib")
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2))


def train_and_log(data_dir: Path, out_dir: Path, c_grid=C_GRID, alias: str | None = None,
                  model: str = "lr"):
    """Train inside one MLflow parent run, register the model, save it. Returns meta."""
    train_path, val_path = data_dir / "train.jsonl", data_dir / "val.jsonl"
    mlflow = tracking.setup()
    with mlflow.start_run(run_name=f"{model_name(model)}-grid") as run:
        mlflow.set_tags({**tracking.required_tags([train_path, val_path]),
                         "rules_fingerprint": rules_fingerprint()})
        pipe, meta = train(read_jsonl(train_path), read_jsonl(val_path), c_grid=c_grid,
                           model=model)
        mlflow.log_params({"model": meta["model"], "C": meta["params"]["C"],
                           "c_grid": ",".join(str(c) for c in c_grid),
                           "n_train": meta["n_train"], "n_val": meta["n_val"]})
        mlflow.log_metrics(flat_metrics(meta["val_metrics"], "val"))
        mlflow.log_dict(meta["thresholds"], "thresholds.json")
        # Input: a 1-D array of question strings; output: one probability per label. A plain
        # list would be turned into a table, which the text pipeline can't read.
        from mlflow.models import infer_signature
        example = np.array(["How many deaths does the pump have?"])
        # MLflow's safe (skops) format asks for the router's own encoder step to be named
        trusted = ({"skops_trusted_types": ["query_router.embed.SentenceEmbedder"]}
                   if model in EMBEDDING_TYPES else {})
        info = mlflow.sklearn.log_model(pipe, name="model",
                                        registered_model_name=tracking.REGISTERED_MODEL,
                                        signature=infer_signature(example,
                                                                  pipe.predict_proba(example)),
                                        input_example=example, **trusted)
        version = str(info.registered_model_version)
        meta.update({"mlflow_run_id": run.info.run_id,
                     "registered_model": tracking.REGISTERED_MODEL, "model_version": version})
        save(pipe, meta, out_dir)
        mlflow.log_artifacts(str(out_dir), "files")
    if alias:
        from mlflow import MlflowClient
        MlflowClient().set_registered_model_alias(tracking.REGISTERED_MODEL, alias, version)
    return meta


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Train the query router's baseline classifier.")
    ap.add_argument("--data-dir", type=Path, default=OUT_DIR)
    ap.add_argument("--out-dir", type=Path, default=MODEL_DIR)
    ap.add_argument("--alias", default=None,
                    help="point this registry alias (e.g. champion, challenger) at the new version")
    ap.add_argument("--recipe", type=Path, default=RECIPE_FILE,
                    help="model type and C grid to train (default query_router/recipe.json)")
    a = ap.parse_args(argv)
    recipe = load_recipe(a.recipe)
    print(f"recipe {a.recipe.name}: {recipe['model']}, C grid {list(recipe['c_grid'])}")
    meta = train_and_log(a.data_dir, a.out_dir, c_grid=recipe["c_grid"], alias=a.alias,
                         model=recipe["model"])
    m = meta["val_metrics"]
    print(f"best C={meta['params']['C']}: val macro-F1 {m['macro_f1']}, "
          f"out_of_scope recall {m['out_of_scope_recall']}, "
          f"false refusals {m['false_refusal_rate']}, exact match {m['exact_match']}")
    print("thresholds:", meta["thresholds"])
    print(f"MLflow run {meta['mlflow_run_id']}: {meta['registered_model']} "
          f"version {meta['model_version']}" + (f", alias {a.alias}" if a.alias else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
