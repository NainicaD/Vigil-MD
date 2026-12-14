"""The served router as the average of the seed models (query_router/ensemble.py)."""
import json
import pathlib

import numpy as np
import pytest

from query_router import ensemble, gate
from query_router import generate as gen
from query_router.labels import LABELS
from query_router.predict import QueryRouter, _steps
from query_router.train import save, train


class Fixed:
    """A member that gives the same scores for every question."""
    def __init__(self, value, named_steps=None):
        self.value, self.named_steps = value, named_steps or {}

    def predict_proba(self, questions):
        return np.full((len(questions), len(LABELS)), self.value)


def test_scores_are_the_mean_of_the_members():
    router = ensemble.AveragedRouter([Fixed(0.2), Fixed(0.4), Fixed(0.9)])
    assert np.allclose(router.predict_proba(['a', 'b']), 0.5)


def test_word_features_come_from_the_first_member():
    first = Fixed(0.1, named_steps={'features': 'first'})
    router = ensemble.AveragedRouter([first, Fixed(0.2, named_steps={'features': 'second'})])
    assert router.named_steps['features'] == 'first'


def test_an_ensemble_needs_members():
    with pytest.raises(ValueError):
        ensemble.AveragedRouter([])


def test_steps_reach_inside_every_member():
    a, b = Fixed(0.1), Fixed(0.2)
    assert _steps(ensemble.AveragedRouter([a, b]))[1:] == [a, b]


def test_members_must_share_labels_rules_and_encoder():
    same = {'labels': list(LABELS), 'rules_fingerprint': 'x', 'encoder': 'e', 'model': 'm'}
    ensemble.check_members([same, dict(same)])
    with pytest.raises(ValueError, match='rules_fingerprint'):
        ensemble.check_members([same, {**same, 'rules_fingerprint': 'y'}])


# ── build from real (small TF-IDF) models ────────────────────────────────────

@pytest.fixture(scope='module')
def built(tmp_path_factory):
    """models/baseline (served seed) and two extra seed models, then the ensemble."""
    root = tmp_path_factory.mktemp('ens')
    model_dir, seeds_dir = root / 'baseline', root / 'seeds'
    for seed, out in [(13, model_dir), (14, seeds_dir / '14'), (15, seeds_dir / '15')]:
        data = gen.generate(n_train=500, n_val=200, seed=seed)
        pipe, meta = train(data['train'], data['val'], c_grid=(2.0,))
        save(pipe, meta, out)
        if seed == 13:
            gen.write_jsonl(data['val'], root / 'val.jsonl')
            single = json.loads((out / 'meta.json').read_text())
        else:
            gen.write_jsonl(data['train'], root / 'gen-seeds' / str(seed) / 'train.jsonl')
    meta = ensemble.build(model_dir, seeds_dir, [14, 15], root / 'val.jsonl',
                          seed_data=root / 'gen-seeds')
    return root, model_dir, seeds_dir, meta, single


def test_thresholds_are_tuned_only_on_questions_no_member_trained_on(built):
    root = built[0]
    val = gen.read_jsonl(root / 'val.jsonl')
    seen = {r['text'].lower() for s in (14, 15)
            for r in gen.read_jsonl(root / 'gen-seeds' / str(s) / 'train.jsonl')}
    overlap = sum(r['text'].lower() in seen for r in val)
    assert overlap > 0                     # templates repeat across seeds: the leak is real
    assert built[3]['ensemble']['val_rows_dropped_overlap'] == overlap
    assert len(ensemble.without_seen(val, [14, 15], root / 'gen-seeds')) == len(val) - overlap


def test_a_missing_seed_training_set_stops_the_build(built, tmp_path):
    with pytest.raises(FileNotFoundError, match='seed 14'):
        ensemble.without_seen([], [14], tmp_path)


def test_the_single_served_model_moves_to_the_seed_folder(built):
    _, _, seeds_dir, meta, single = built
    kept = json.loads((seeds_dir / '13' / 'meta.json').read_text())
    assert kept == single and 'ensemble' not in kept
    assert meta['ensemble']['members'] == [13, 14, 15]
    assert set(meta['ensemble']['member_thresholds']) == {'13', '14', '15'}
    assert set(meta['thresholds']) == set(LABELS)


def test_the_ensemble_loads_and_classifies(built):
    _, model_dir, _, _, _ = built
    clf = QueryRouter.load(model_dir)
    assert isinstance(clf.pipe, ensemble.AveragedRouter) and len(clf.pipe.members) == 3
    assert type(clf.pipe).__module__ == 'query_router.ensemble'
    out = clf.classify('How many deaths has the t:slim X2 pump had?')
    assert set(out['scores']) == set(LABELS)
    assert out['unknown_word_share'] is not None


def test_building_twice_keeps_the_single_model(built):
    root, model_dir, seeds_dir, _, single = built
    again = ensemble.build(model_dir, seeds_dir, [14, 15], root / 'val.jsonl',
                           seed_data=root / 'gen-seeds')
    assert json.loads((seeds_dir / '13' / 'meta.json').read_text()) == single
    assert again['ensemble']['members'] == [13, 14, 15]


def test_a_missing_member_stops_the_build(tmp_path, built):
    _, model_dir, _, _, _ = built
    with pytest.raises(FileNotFoundError, match='query_router.seeds'):
        ensemble.build(model_dir, tmp_path, [14], tmp_path / 'val.jsonl')


# ── gate: floors on the ensemble, seed mean over single models ───────────────

def test_the_gate_averages_the_single_members_of_an_ensemble(monkeypatch, tmp_path):
    for seed in (13, 14, 15):
        (tmp_path / str(seed)).mkdir()
        (tmp_path / str(seed) / 'meta.json').write_text('{}')
    single = {tmp_path / '13': 0.8, tmp_path / '14': 0.9, tmp_path / '15': 0.7}
    monkeypatch.setattr(gate, 'model_metrics',
                        lambda d, t, f: {'metrics': {'macro_f1': single[d]}})
    cand = {'metrics': {'macro_f1': 0.95}, 'ensemble': [13, 14, 15]}
    out = gate.with_seeds(cand, {'seeds': {'extra': [14, 15]}}, tmp_path,
                          pathlib.Path('t'), pathlib.Path('f'))
    assert out['seed_mean'] == {'macro_f1': 0.8}           # not the ensemble's 0.95
    assert out['metrics'] == {'macro_f1': 0.95}            # floors stay on the served model
    assert out['seeds'] == [13, 14, 15] and len(out['seed_runs']) == 3
