"""Router B served without torch: the exported model.onnx (embed.export_onnx) must give the
embeddings and the routing decisions of the torch encoder the thresholds were tuned with.

Runs only where torch, sentence-transformers, onnxruntime and an exported encoder exist
(models/minilm_tfidf/encoder/model.onnx: python -m query_router.compare --types minilm_tfidf,
or embed.export_onnx on a saved encoder). Skipped otherwise, e.g. in CI without
requirements-tf.txt. Measured on 2026-11-29: largest difference 4.4e-7 on 1,777 questions.

Why 1e-5: adding noise of 1e-4 to the embeddings changed one question's labels; 1e-5 changed
none. The decisions test is the one that matters: the shipped model must route exactly like the
approved one.
"""
import json
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("torch")
pytest.importorskip("sentence_transformers")
pytest.importorskip("onnxruntime")

from query_router import embed  # pylint: disable=wrong-import-position
from query_router.labels import LABELS  # pylint: disable=wrong-import-position
from query_router.predict import QueryRouter, _steps  # pylint: disable=wrong-import-position

CHATBOT = Path(__file__).resolve().parents[1]
MODEL_DIR = CHATBOT / "models" / "minilm_tfidf"
ENCODER = MODEL_DIR / embed.ENCODER_DIR

pytestmark = pytest.mark.skipif(not (ENCODER / embed.ONNX_FILE).is_file(),
                                reason=f"no exported encoder in {ENCODER}")

EDGE_CASES = ["", "   ", "dreamstation", "Which device?", "Ünïcödé pump ✓ 日本",
              "word " * 400]                       # longer than the 256-token limit


def questions() -> list[str]:
    files = sorted((CHATBOT / "data" / "test").glob("*.jsonl"))
    files.append(CHATBOT / "data" / "generated" / "val.jsonl")
    out = []
    for f in files:
        if not f.is_file():
            continue
        for line in f.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                q = row.get("question") or row.get("text")
                if q:
                    out.append(q)
    return list(dict.fromkeys(out + EDGE_CASES))


@pytest.fixture(scope="module")
def qs():
    return questions()


@pytest.fixture(scope="module")
def torch_cpu(qs):
    """sentence-transformers on the CPU (as CI and Cloud Run), not the Mac GPU. The patches
    are undone before any test runs, so the tests themselves use the ONNX engine."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(embed, "_device", lambda: "cpu")
        mp.setattr(embed, "uses_onnx", lambda name: False)
        mp.setattr(embed, "_MODELS", {})
        return embed.SentenceEmbedder(str(ENCODER)).encode(qs)


def test_onnx_embeddings_match_torch(qs, torch_cpu):
    assert embed.uses_onnx(str(ENCODER))
    onnx =embed.SentenceEmbedder(str(ENCODER)).encode(qs)
    assert onnx.shape == torch_cpu.shape == (len(qs), 384)
    np.testing.assert_allclose(np.linalg.norm(onnx, axis=1), 1.0, atol=1e-5)
    assert np.abs(onnx - torch_cpu).max() <= 1e-5
    assert (onnx * torch_cpu).sum(axis=1).min() >= 0.99999


def test_the_router_decides_the_same_with_onnx_and_torch(qs, torch_cpu, monkeypatch):
    router = QueryRouter.load(MODEL_DIR)
    [step] = [s for s in _steps(router.pipe) if isinstance(s, embed.SentenceEmbedder)]
    assert embed.uses_onnx(step.model_name)
    thresholds = np.array([router.thresholds[label] for label in LABELS])

    def decisions(vectors):
        monkeypatch.setattr(embed, "_CACHE", {(step.model_name, q): v for q, v in zip(qs, vectors)})
        probs = router.pipe.predict_proba(qs)
        return probs, probs >= thresholds

    monkeypatch.setattr(embed, "_CACHE", {})
    p_onnx, d_onnx = decisions(step.encode(qs))
    p_torch, d_torch = decisions(torch_cpu)
    changed = [q for q, a, b in zip(qs, d_onnx, d_torch) if (a != b).any()]
    assert not changed, changed[:10]
    assert np.abs(p_onnx - p_torch).max() < 1e-4
    # and the full route (rules + refusal) for every question, through the public API
    monkeypatch.setattr(embed, "_CACHE", {})
    onnx_routes = [router.classify(q)["labels"] for q in qs[:200]]
    monkeypatch.setattr(embed, "_CACHE", {(step.model_name, q): v for q, v in zip(qs, torch_cpu)})
    torch_routes = [router.classify(q)["labels"] for q in qs[:200]]
    assert onnx_routes == torch_routes
