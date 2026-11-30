"""MiniLM router candidates (item C): query_router/embed.py and its use in train, compare and
predict. A fake encoder stands in for MiniLM, so these tests need neither torch, onnxruntime nor
a download. The real ONNX-against-torch check is tests/test_onnx_embed.py."""
import hashlib
import json
import pickle
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from query_router import compare
from query_router import embed
from query_router import generate as gen
from query_router.predict import QueryRouter, _steps
from query_router.train import build_pipeline

CHATBOT = Path(__file__).resolve().parents[1]


class FakeEncoder:
    """Deterministic 16-number vectors from the words of a question (unit length)."""

    def __init__(self):
        self.encoded = 0

    def encode(self, texts, **_):
        self.encoded += len(texts)
        out = np.zeros((len(texts), 16), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in t.lower().split():
                out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % 16] += 1.0
        return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)

    def save(self, folder):
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / "config.json").write_text("{}")


@pytest.fixture
def fake(monkeypatch):
    enc = FakeEncoder()
    monkeypatch.setattr(embed, "_CACHE", {})
    monkeypatch.setattr(embed, "_encoder", lambda name: enc)
    exported = []

    def fake_export(folder):                  # the real one needs torch and the MiniLM weights
        exported.append(Path(folder))
        return Path(folder) / embed.ONNX_FILE
    monkeypatch.setattr(embed, "export_onnx", fake_export)
    enc.exported = exported
    return enc


@pytest.fixture(scope="module")
def data():
    return gen.generate(n_train=400, n_val=150, seed=7)


def test_embeddings_are_cached_per_question(fake):
    step = embed.SentenceEmbedder()
    a = step.transform(["any deaths?", "any deaths?", "who makes it"])
    assert a.shape == (3, 16) and fake.encoded == 2          # duplicates encoded once
    step.transform(["any deaths?"])
    assert fake.encoded == 2                                 # and never again


def test_the_pickled_step_holds_settings_not_weights(fake):
    step = embed.SentenceEmbedder()
    step.transform(["any deaths?"])
    assert set(vars(pickle.loads(pickle.dumps(step)))) == {"model_name", "batch_size"}


@pytest.mark.parametrize("kind", ["minilm", "minilm_tfidf"])
def test_embedding_pipelines_fit_and_predict(fake, data, kind):
    rows = data["train"]
    pipe = build_pipeline(C=4.0, model=kind).fit(
        [r["text"] for r in rows], np.array([[int(l in r["labels"]) for l in
                                              ("counts", "problems", "recalls", "narratives",
                                               "identity", "out_of_scope")] for r in rows]))
    assert pipe.predict_proba(["Was the DreamStation recalled?"]).shape == (1, 6)


def test_a_saved_candidate_loads_its_own_encoder(fake, data, tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "MODELS_DIR", tmp_path)
    best = compare.best_per_type(data["train"], data["val"], grids={"minilm_tfidf": (1.0,)})
    params, pipe, scores, thresholds = best["minilm_tfidf"]
    meta = compare.save_candidate("minilm_tfidf", params, pipe, scores, thresholds, 400, 150)
    out = tmp_path / "minilm_tfidf"
    assert meta["model"] == "minilm_tfidf" and meta["encoder"] == embed.DEFAULT_MODEL
    assert meta["encoder_format"] == "onnx" and fake.exported == [out / embed.ENCODER_DIR]
    assert json.loads((out / "meta.json").read_text())["encoder"] == embed.DEFAULT_MODEL
    assert (out / embed.ENCODER_DIR / "config.json").exists()
    router = QueryRouter.load(out)
    [step] = [s for s in _steps(router.pipe) if isinstance(s, embed.SentenceEmbedder)]
    assert step.model_name == str(out / embed.ENCODER_DIR)   # local weights, no download
    out_ = router.classify("Was the DreamStation recalled?")
    assert set(out_) >= {"labels", "run_queries", "scores"}
    assert out_["unknown_word_share"] is not None             # TF-IDF part still reports drift


def test_a_candidate_without_its_encoder_folder_is_refused(fake, data, tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "MODELS_DIR", tmp_path)
    best = compare.best_per_type(data["train"], data["val"], grids={"minilm": (1.0,)})
    compare.save_candidate("minilm", *best["minilm"], 400, 150)
    (tmp_path / "minilm" / embed.ENCODER_DIR / "config.json").unlink()
    (tmp_path / "minilm" / embed.ENCODER_DIR).rmdir()
    with pytest.raises(FileNotFoundError, match="no saved encoder"):
        QueryRouter.load(tmp_path / "minilm")


def test_the_default_comparison_does_not_include_minilm():
    assert set(compare.DEFAULT_TYPES) == {"lr", "svm", "nb"}


def test_the_router_and_chatbot_import_without_torch():
    # CI installs requirements.txt only: nothing outside embed.py may import torch (or
    # onnxruntime, which only a MiniLM router needs, when it encodes).
    code = ("import sys; import query_router.train, query_router.predict, query_router.compare, "
            "query_router.embed, answer.pipeline, api.app; "
            "print('ok' if not {'torch', 'sentence_transformers', 'onnxruntime'} & set(sys.modules) "
            "else 'torch imported')")
    done = subprocess.run([sys.executable, "-c", code], cwd=CHATBOT, capture_output=True,
                          text=True, check=False)
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr[-2000:]


# ── ONNX engine (serving without torch) ──────────────────────────────────────

def test_mean_pool_ignores_padding_and_returns_unit_vectors():
    hidden = np.array([[[1.0, 0.0], [3.0, 0.0], [100.0, 100.0]],     # last token is padding
                       [[0.0, 2.0], [0.0, 2.0], [0.0, 2.0]]], dtype=np.float32)
    mask = np.array([[1, 1, 0], [1, 1, 1]])
    out = embed.mean_pool(hidden, mask)
    assert out.dtype == np.float32
    np.testing.assert_allclose(out, [[1.0, 0.0], [0.0, 1.0]], atol=1e-7)


def test_the_engine_follows_the_encoder_folder(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(embed, "_CACHE", {})
    monkeypatch.setattr(embed, "_encode_onnx",
                        lambda folder, texts, bs: calls.append(("onnx", folder)) or
                        np.ones((len(texts), 4), dtype=np.float32))
    monkeypatch.setattr(embed, "_encoder", lambda name: calls.append(("torch", name)) or
                        type("E", (), {"encode": lambda self, t, **_: np.ones((len(t), 4))})())
    folder = tmp_path / embed.ENCODER_DIR
    folder.mkdir()
    embed.SentenceEmbedder(str(folder)).transform(["a"])
    (folder / embed.ONNX_FILE).write_bytes(b"")
    embed.SentenceEmbedder(str(folder)).transform(["b"])
    assert calls == [("torch", str(folder)), ("onnx", str(folder))]


def test_an_onnx_encoder_without_its_tokenizer_is_refused(tmp_path):
    folder = tmp_path / embed.ENCODER_DIR
    folder.mkdir()
    (folder / embed.ONNX_FILE).write_bytes(b"")
    with pytest.raises(FileNotFoundError, match="tokenizer.json"):
        embed.SentenceEmbedder().use_saved_encoder(tmp_path)
    (folder / embed.TOKENIZER_FILE).write_text("{}")
    step = embed.SentenceEmbedder()
    step.use_saved_encoder(tmp_path)
    assert step.model_name == str(folder)


def test_the_cache_is_emptied_when_full(fake, monkeypatch):
    monkeypatch.setattr(embed, "CACHE_MAX", 3)
    step = embed.SentenceEmbedder()
    step.transform(["a", "b", "c"])
    assert len(embed._CACHE) == 3
    out = step.transform(["d", "a"])               # would make 4: emptied, then both encoded
    assert len(embed._CACHE) == 2 and out.shape == (2, 16)


# ── router B through train.py (recipe.json) and the flat published bundle ────

def test_the_recipe_names_router_b_and_is_valid():
    from query_router import train
    recipe = train.load_recipe()
    assert recipe == {"model": "minilm_tfidf", "c_grid": (1.0, 4.0, 16.0)}


def test_a_recipe_with_an_unknown_model_is_refused(tmp_path):
    from query_router import train
    bad = tmp_path / "recipe.json"
    bad.write_text(json.dumps({"model": "gpt", "c_grid": [1.0]}))
    with pytest.raises(ValueError, match="recipe model"):
        train.load_recipe(bad)


def test_train_makes_router_b_with_its_pinned_encoder(fake, data, tmp_path):
    from query_router import train
    pipe, meta = train.train(data["train"], data["val"], c_grid=(1.0,), model="minilm_tfidf")
    assert meta["model"] == "minilm_tfidf" and meta["params"] == {"model": "minilm_tfidf", "C": 1.0}
    assert meta["encoder"] == embed.DEFAULT_MODEL
    assert meta["encoder_revision"] == embed.DEFAULT_REVISION
    train.save(pipe, meta, tmp_path)
    assert fake.exported == [tmp_path / embed.ENCODER_DIR]           # exported once
    train.save(pipe, meta, tmp_path, encoder=False)                    # meta only: no export
    assert fake.exported == [tmp_path / embed.ENCODER_DIR]
    assert json.loads((tmp_path / "meta.json").read_text())["encoder_format"] == "onnx"


def test_train_without_a_model_stays_tfidf(data):
    from query_router import train
    _, meta = train.train(data["train"], data["val"], c_grid=(1.0,))
    assert meta["model"] == "tfidf_lr" and meta["params"] == {"C": 1.0}
    assert "encoder" not in meta


def test_the_pinned_revision_is_used_for_the_hub_model_only(monkeypatch):
    import sys
    import types
    made = []
    st = types.ModuleType("sentence_transformers")
    st.SentenceTransformer = lambda name, **kw: made.append((name, kw)) or object()
    monkeypatch.setitem(sys.modules, "sentence_transformers", st)
    monkeypatch.setattr(embed, "_MODELS", {})
    monkeypatch.delenv("VIGIL_EMBED_DEVICE", raising=False)
    embed._encoder(embed.DEFAULT_MODEL)
    embed._encoder("/some/saved/encoder")
    assert made == [(embed.DEFAULT_MODEL, {"device": "cpu", "revision": embed.DEFAULT_REVISION}),
                    ("/some/saved/encoder", {"device": "cpu"})]


def test_a_flat_published_bundle_loads_its_onnx_encoder(tmp_path):
    (tmp_path / embed.ONNX_FILE).write_bytes(b"")
    (tmp_path / embed.TOKENIZER_FILE).write_text("{}")
    step = embed.SentenceEmbedder()
    step.use_saved_encoder(tmp_path)
    assert step.model_name == str(tmp_path) and embed.uses_onnx(step.model_name)


def test_ci_caches_and_the_image_trains_the_pinned_encoder():
    repo = CHATBOT.parents[1]
    for wf in ("tests.yml", "chatbot-publish.yml"):
        text = (repo / ".github" / "workflows" / wf).read_text()
        assert f"hf-all-MiniLM-L6-v2-{embed.DEFAULT_REVISION}" in text, wf
        assert "download.pytorch.org/whl/cpu" in text and "VIGIL_REQUIRE_ONNX_CHECK" in text, wf
    dockerfile = (CHATBOT / "Dockerfile").read_text()
    assert "download.pytorch.org/whl/cpu" in dockerfile and "--bundle /model" in dockerfile


def test_importance_explains_router_b(fake, data, tmp_path):
    from query_router import importance, train
    pipe, meta = train.train(data["train"], data["val"], c_grid=(1.0,), model="minilm_tfidf")
    train.save(pipe, meta, tmp_path / "m")
    val = tmp_path / "val.jsonl"
    val.write_text("\n".join(json.dumps(r) for r in data["val"][:50]))
    report = importance.run(tmp_path / "m", tmp_path / "out", top_n=5, val=val)
    counts = report["features"]["counts"]
    assert len(counts["word_positive"]) == 5 and len(counts["char_positive"]) == 5
    assert set(report["embedding_share"]) == set(importance.labels.LABELS)
    assert all(0.0 <= v <= 1.0 for v in report["embedding_share"].values())


def test_importance_of_the_tfidf_router_has_no_embedding_share(data, tmp_path):
    from query_router import importance, train
    pipe, meta = train.train(data["train"], data["val"], c_grid=(1.0,))
    train.save(pipe, meta, tmp_path / "m")
    assert importance.run(tmp_path / "m", tmp_path / "out", top_n=3)["embedding_share"] is None
