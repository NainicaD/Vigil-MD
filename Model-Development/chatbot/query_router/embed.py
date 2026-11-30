"""Sentence embeddings as an sklearn step, for the MiniLM router candidates (item C).

    SentenceEmbedder()        all-MiniLM-L6-v2: 384 numbers per question, length 1

The encoder is a frozen, pretrained model: fit() learns nothing, transform() encodes. Only the
logistic regression after it is trained, so a candidate is chosen and its thresholds tuned on
validation exactly like the TF-IDF models (train.fit_and_score).

Two engines, picked by what the encoder folder holds:
  model.onnx (export_onnx)   onnxruntime + tokenizers, no torch: the website (requirements-serve.txt)
  otherwise                  torch + sentence-transformers (requirements-tf.txt): training
Both give the same numbers (tests/test_onnx_embed.py: largest difference about 4e-7, identical
router decisions). ONNX mean pooling and normalisation copy the saved sentence-transformers
modules (1_Pooling: mean over real tokens, 2_Normalize: length 1).

torch, sentence-transformers and onnxruntime are imported only when a question is encoded, so the
rest of the router (and CI, which does not install them) never needs them.

Encoding runs on the CPU (VIGIL_EMBED_DEVICE overrides it), as CI and Cloud Run do, so a model
trained on a laptop and its retrain in CI see the same numbers. The encoder is pinned to one
Hugging Face revision (DEFAULT_REVISION), so an upstream change cannot alter a retrain.

Saving: the pickled step (model.joblib) holds the settings only, never the weights. save_encoder()
writes the weights next to it (models/<dir>/encoder/), export_onnx() adds model.onnx there, and
predict.QueryRouter.load points the step at that folder, so a saved model does not download
anything at run time. The published bundle (publish.py) is flat: model.onnx and tokenizer.json
next to model.joblib, without the torch weights; use_saved_encoder() accepts both layouts.
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from sklearn.base import BaseEstimator, TransformerMixin

DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
# The Hugging Face commit B was trained with (its saved weights equal this revision's).
DEFAULT_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
ENCODER_DIR = "encoder"
ONNX_FILE = "model.onnx"
TOKENIZER_FILE = "tokenizer.json"
ONNX_INPUTS = ("input_ids", "attention_mask", "token_type_ids")

# Embeddings per (encoder, question), shared by every grid setting of one run: the encoder is
# frozen, so a question's embedding never changes. Not saved with the model. Emptied when it
# reaches CACHE_MAX questions (about 35 MB), so a long-running server does not grow without end;
# training uses about 6,800 different questions and never reaches it.
CACHE_MAX = 20_000
_CACHE: dict[tuple[str, str], np.ndarray] = {}
_MODELS: dict[str, object] = {}
_ONNX: dict[str, tuple] = {}         # encoder folder -> (onnxruntime session, tokenizer)


def _device() -> str:
    return os.environ.get("VIGIL_EMBED_DEVICE", "cpu")


def _encoder(name: str):
    if name not in _MODELS:
        from sentence_transformers import SentenceTransformer  # pylint: disable=import-outside-toplevel
        pinned = {"revision": DEFAULT_REVISION} if name == DEFAULT_MODEL else {}
        _MODELS[name] = SentenceTransformer(name, device=_device(), **pinned)
    return _MODELS[name]


def uses_onnx(name: str) -> bool:
    """True when `name` is an encoder folder with an exported model.onnx."""
    return (Path(name) / ONNX_FILE).is_file()


def _onnx(folder: str):
    if folder not in _ONNX:
        import onnxruntime as ort  # pylint: disable=import-outside-toplevel
        from tokenizers import Tokenizer  # pylint: disable=import-outside-toplevel
        session = ort.InferenceSession(str(Path(folder) / ONNX_FILE),
                                       providers=["CPUExecutionProvider"])
        _ONNX[folder] = (session, Tokenizer.from_file(str(Path(folder) / TOKENIZER_FILE)))
    return _ONNX[folder]


def mean_pool(hidden: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Mean over the real tokens (mask 1), then length 1: sentence-transformers' Pooling(mean)
    + Normalize. hidden (n, tokens, dim), mask (n, tokens) -> (n, dim) float32."""
    m = mask[..., None].astype(np.float32)
    vecs = (hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
    return (vecs / np.clip(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-12, None)
            ).astype(np.float32)


def _encode_onnx(folder: str, texts: list[str], batch_size: int) -> np.ndarray:
    session, tokenizer = _onnx(folder)
    out = []
    for i in range(0, len(texts), batch_size):
        enc = tokenizer.encode_batch(texts[i:i + batch_size])   # cuts at 256, pads the batch
        feed = {"input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in enc], dtype=np.int64)}
        hidden = session.run(["last_hidden_state"], feed)[0]
        out.append(mean_pool(hidden, feed["attention_mask"]))
    return np.vstack(out)


def export_onnx(folder: Path) -> Path:
    """Writes folder/model.onnx from the weights save_encoder() wrote there (needs torch, so
    training only). Batch size and question length stay variable. Returns the file."""
    import torch  # pylint: disable=import-outside-toplevel
    from transformers import AutoModel  # pylint: disable=import-outside-toplevel

    class _Hidden(torch.nn.Module):            # tensors in, last_hidden_state out
        def __init__(self, model):
            super().__init__()
            self.model = model

        def forward(self, input_ids, attention_mask, token_type_ids):
            return self.model(input_ids=input_ids, attention_mask=attention_mask,
                              token_type_ids=token_type_ids).last_hidden_state

    folder = Path(folder)
    wrapped = _Hidden(AutoModel.from_pretrained(str(folder))).eval()
    example = tuple(torch.ones(2, 8, dtype=torch.long) for _ in ONNX_INPUTS)
    batch, tokens = torch.export.Dim("batch"), torch.export.Dim("tokens")
    out = folder / ONNX_FILE
    with torch.no_grad():
        torch.onnx.export(wrapped, example, str(out), input_names=list(ONNX_INPUTS),
                          output_names=["last_hidden_state"], dynamo=True, external_data=False,
                          dynamic_shapes={n: {0: batch, 1: tokens} for n in ONNX_INPUTS})
    _ONNX.pop(str(folder), None)
    return out


class SentenceEmbedder(BaseEstimator, TransformerMixin):
    """Questions -> normalised sentence embeddings (n, dim)."""

    def __init__(self, model_name: str = DEFAULT_MODEL, batch_size: int = 128):
        self.model_name = model_name
        self.batch_size = batch_size

    def fit(self, X, y=None):  # pylint: disable=unused-argument
        return self

    def encode(self, texts: list[str]) -> np.ndarray:
        """Encodes without the cache, with the engine the encoder folder selects."""
        if uses_onnx(self.model_name):
            return _encode_onnx(self.model_name, texts, self.batch_size)
        return _encoder(self.model_name).encode(
            texts, batch_size=self.batch_size, normalize_embeddings=True,
            convert_to_numpy=True, show_progress_bar=False).astype(np.float32)

    def transform(self, X) -> np.ndarray:
        texts = [str(x) for x in X]
        todo = list(dict.fromkeys(t for t in texts if (self.model_name, t) not in _CACHE))
        if todo:
            if len(_CACHE) + len(todo) > CACHE_MAX:
                _CACHE.clear()
                todo = list(dict.fromkeys(texts))
            for t, v in zip(todo, self.encode(todo)):
                _CACHE[(self.model_name, t)] = v.astype(np.float32)
        return np.vstack([_CACHE[(self.model_name, t)] for t in texts])

    def save_encoder(self, model_dir: Path) -> Path:
        """Writes the encoder's weights to model_dir/encoder/ and returns that folder."""
        out = Path(model_dir) / ENCODER_DIR
        _encoder(self.model_name).save(str(out))
        return out

    def use_saved_encoder(self, model_dir: Path) -> None:
        """Points the step at the weights saved by save_encoder(): model_dir/encoder/, or
        model_dir itself for a flat published bundle (model.onnx next to model.joblib)."""
        folder = Path(model_dir) / ENCODER_DIR
        if not folder.is_dir() and uses_onnx(str(model_dir)):
            folder = Path(model_dir)
        if not folder.is_dir():
            raise FileNotFoundError(f"no saved encoder in {folder}")
        if uses_onnx(str(folder)) and not (folder / TOKENIZER_FILE).is_file():
            raise FileNotFoundError(f"{folder / ONNX_FILE} has no {TOKENIZER_FILE} next to it")
        self.model_name = str(folder)
