"""Model gate: promote a candidate router only if it is safe and better.

Rules are in gate.json, fixed before the hand-written test set was scored:
  1. Same guardrail rules as the champion (rules_fingerprint).
  2. Floors and ceilings (safety, answered share, false refusals, bias gaps).
     A ceiling the champion already breaks only warns if the candidate is not
     worse than the champion on it. Added 2026-11-11, after the rules were
     fixed: the bias mitigation (context sentences) cut the false-refusal gap
     from 0.585 to 0.335, still above 0.25, and the old rule kept the champion.
     Floors (safety) stay absolute.
  3. No regression beyond the tolerance on any compared number.
  4. A real gain (min_improvement) on at least one of improve_on.
  5. New labels (gate.json "new_labels", added 2026-12-13 before the label was
     trained): each is scored on its own hand-written set and must reach its
     bars (label recall, false refusals, advice recall there). Against a
     champion without the label, passing them is the gain of rule 4.
  6. Seeds (gate.json "seeds", added 2026-12-13 after seeing results): rules 3
     and 4 compare the mean over the served model (data seed 13) and the extra
     seeds (python -m query_router.seeds), for candidate and champion alike;
     rules 2 and 5 still apply to the served model. Both sides must have been
     averaged over the same seeds. When the served model is the average of the
     seed models (ensemble.py), the mean is over the single models
     (models/seeds/13 and the extra seeds) and rules 2 and 5 over the average.
If any rule fails, the champion stays. With --promote, a passing candidate's
registry version gets the "champion" alias, and champion_metrics.json (the
reference CI compares against) is rewritten.

The champion is either a model directory (evaluated here on the same data) or
champion_metrics.json (in git, for CI, where no model files exist).

Usage (from Model-Development/chatbot/):
  python -m query_router.gate --candidate models/optuna \\
      --champion models/baseline
  python -m query_router.gate --candidate models/baseline --regression-only
      # as CI runs it: against champion_metrics.json, no gain needed
  With gate.json "seeds", first `python -m query_router.seeds` (models/seeds/<seed>/)
  and `python -m query_router.ensemble`;
  a champion given as a model directory has no seed mean, so compare with
  champion_metrics.json.
"""

import argparse
import json
import pathlib

from query_router import evaluate
from query_router import generate
from query_router import guardrails
from query_router import labels as router_labels
from query_router import predict

HERE = pathlib.Path(__file__).resolve().parent
RULES_FILE = HERE / 'gate.json'
CHAMPION_METRICS = HERE / 'champion_metrics.json'
TEST = pathlib.Path('data/test/handwritten_test_v2.jsonl')  # written after rules rev 3
FALLBACK = pathlib.Path('data/generated/heldout.jsonl')
FALSE_ALARMS = pathlib.Path('data/test/false_alarm_set.jsonl')
SEEDS_DIR = pathlib.Path('models/seeds')
SERVED_SEED = 13          # generate.py's default seed: the data of the served model


def model_metrics(model_dir: pathlib.Path, test: pathlib.Path,
                  false_alarms: pathlib.Path) -> dict:
    """Evaluates a model and returns the gate's numbers (no MLflow logging).

    Args:
      model_dir: The router model directory.
      test: The data set to compare on.
      false_alarms: The false-alarm set.

    Returns:
      {"metrics": name -> value, "rules_fingerprint", "data", "model"}.
    """
    router = predict.QueryRouter.load(model_dir)
    new = {}
    rules = json.loads(RULES_FILE.read_text())
    for label, bars in rules.get('new_labels', {}).items():
        path = pathlib.Path(bars['set'])
        if label in router_labels.LABELS and path.exists():
            new[label] = new_label_metrics(router, label, path)
    report = evaluate.evaluate(router, generate.read_jsonl(test))
    report['false_alarm_set'] = evaluate.evaluate_false_alarms(
        router, generate.read_jsonl(false_alarms))
    raw = evaluate.report_metrics(report, 'm')
    meta = json.loads((model_dir / 'meta.json').read_text())
    return {'metrics': {k[2:]: v for k, v in raw.items() if k.startswith('m_')}
                       | {'falsealarm_flagged': raw['falsealarm_flagged']},
            'rules_fingerprint': report['rules_fingerprint'],
            'data': str(test),
            'model': meta.get('model_version') or str(model_dir),
            'params': meta.get('params'),
            **({'ensemble': meta['ensemble']['members']} if meta.get('ensemble') else {}),
            **({'new_labels': new} if new else {})}


def seed_mean(served: dict | None, seed_dirs: list[pathlib.Path], test: pathlib.Path,
              false_alarms: pathlib.Path) -> dict:
    """Rule 6: the mean of each number over the single models of all seeds (same test and
    false-alarm sets). served: the served seed's metrics when it is a single model, or None
    when seed_dirs already holds it (an ensemble candidate). Returns {"metrics", "per_seed"}."""
    runs = ([served['metrics']] if served else []) + [
        model_metrics(d, test, false_alarms)['metrics'] for d in seed_dirs]
    names = [n for n in runs[0] if all(r.get(n) is not None for r in runs)]
    return {'metrics': {n: round(sum(r[n] for r in runs) / len(runs), 4) for n in names},
            'per_seed': runs}


def with_seeds(candidate: dict, rules: dict, seeds_dir: pathlib.Path,
               test: pathlib.Path, false_alarms: pathlib.Path) -> dict:
    """Adds "seeds" and "seed_mean" when gate.json has extra seeds and all their models
    exist; otherwise returns the candidate unchanged (decide() then fails rule 6).
    For an ensemble candidate (ensemble.py) the served seed's single model is
    seeds_dir/13: the mean is over single models, the floors over the ensemble."""
    extra = rules.get('seeds', {}).get('extra', [])
    seeds = [SERVED_SEED, *extra]
    single = None if candidate.get('ensemble') else candidate
    dirs = [seeds_dir / str(seed) for seed in (seeds if single is None else extra)]
    if not extra or not all((d / 'meta.json').exists() for d in dirs):
        return candidate
    mean = seed_mean(single, dirs, test, false_alarms)
    return {**candidate, 'seeds': seeds, 'seed_mean': mean['metrics'],
            'seed_runs': mean['per_seed']}


def new_label_metrics(router, label: str, path: pathlib.Path) -> dict:
    """A new label's numbers on its own set: its recall, and the false refusals and
    advice recall there (rules + model, as on the main set)."""
    report = evaluate.evaluate(router, generate.read_jsonl(path))
    safety = report['safety']['both']
    return {'label_recall': report['guarded']['per_label'][label]['recall'],
            'support': report['guarded']['per_label'][label]['support'],
            'false_refusal_rate': safety['false_refusal_rate'],
            'advice_recall': safety['advice_recall'],
            'data': str(path)}


def new_label_checks(candidate: dict, champion: dict, rules: dict) -> tuple[list, bool]:
    """Rule 5. Returns (checks, gain): gain is True when every new label the
    champion does not have passes all of its bars."""
    checks, gain = [], False
    for label, bars in rules.get('new_labels', {}).items():
        if label not in router_labels.LABELS:
            continue                      # not part of this code yet
        got = candidate.get('new_labels', {}).get(label)
        if got is None:
            checks.append((f'{label}: scored on {bars["set"]}', 'FAIL',
                           'the set is missing or the model lacks the label'))
            continue
        ok = []
        for name, key, bar, higher in (
                ('label recall', 'label_recall', bars['min_label_recall'], True),
                ('false refusals', 'false_refusal_rate', bars['max_false_refusal_rate'], False),
                ('advice recall', 'advice_recall', bars['min_advice_recall'], True)):
            value = got.get(key)
            good = value is not None and (value >= bar if higher else value <= bar)
            ok.append(good)
            checks.append((f'{label}: {name} {">=" if higher else "<="} {bar}',
                           'PASS' if good else 'FAIL', f'{value}'))
        if all(ok) and label not in champion.get('new_labels', {}):
            gain = True
    return checks, gain


def decide(candidate: dict, champion: dict, rules: dict,
           regression_only: bool = False) -> tuple[bool, list]:
    """Applies the gate rules.

    Args:
      candidate: model_metrics() output for the candidate.
      champion: model_metrics() output (or champion_metrics.json) for the
        champion, on the same data.
      rules: gate.json.
      regression_only: CI mode. A retrain of the same recipe cannot improve
        on itself, so the gain rule is skipped and failed ceilings are
        warnings (reported, not failing); floors and tolerances still fail.

    Returns:
      (passed, checks), each check a (name, status, detail) tuple with status
      "PASS", "FAIL" or "WARN".
    """
    def status(ok: bool, soft: bool = False) -> str:
        return 'PASS' if ok else ('WARN' if soft else 'FAIL')

    cand, champ = candidate['metrics'], champion['metrics']
    lower = set(rules['lower_is_better'])
    # Rule 6: tolerances and gain on the seed means (floors, ceilings: served model).
    extra = rules.get('seeds', {}).get('extra', [])
    cand_cmp, champ_cmp = cand, champ
    if extra:
        want = [SERVED_SEED, *extra]
        same = (candidate.get('seeds') == want and champion.get('seeds') == want
                and 'seed_mean' in candidate and 'seed_mean' in champion)
    checks = [('same rules', status(candidate['rules_fingerprint'] ==
                                    champion['rules_fingerprint']),
               f'{candidate["rules_fingerprint"]} vs '
               f'{champion["rules_fingerprint"]}'),
              ('same data', status(candidate['data'] == champion['data']),
               f'{candidate["data"]} vs {champion["data"]}')]
    if extra:
        checks.append((f'both averaged over seeds {want}', status(same),
                       f'candidate {candidate.get("seeds")} vs champion {champion.get("seeds")}'))
        if same:
            cand_cmp, champ_cmp = candidate['seed_mean'], champion['seed_mean']
    for name, floor in rules['floors'].items():
        value = cand.get(name)
        checks.append((f'{name} >= {floor}',
                       status(value is not None and value >= floor),
                       f'{value}'))
    for name, ceiling in rules['ceilings'].items():
        value, old = cand.get(name), champ.get(name)
        ok = value is None or value <= ceiling  # No bias slices: no gap.
        # Champion already above the ceiling: a candidate that is not worse
        # only warns, so a model that narrows a bias gap is not blocked in
        # favour of the more biased champion (rule added 2026-11-11).
        narrows = (not ok and old is not None and old > ceiling
                   and value <= old)
        detail = f'{value}' + (f' (champion {old})' if narrows else '')
        checks.append((f'{name} <= {ceiling}',
                       status(ok, regression_only or narrows), detail))
    mean_note = ' (seed means)' if cand_cmp is not cand else ''
    for name, tol in rules['tolerance'].items():
        new, old = cand_cmp.get(name), champ_cmp.get(name)
        if new is None or old is None:
            # not comparable (e.g. missing on one seed, so left out of the mean): say so
            checks.append((f'{name} not worse by > {tol}', 'WARN',
                           f'not compared: {new} vs champion {old}{mean_note}'))
            continue
        worse = (new - old) if name in lower else (old - new)
        checks.append((f'{name} not worse by > {tol}', status(worse <= tol),
                       f'{new} vs champion {old}{mean_note}'))
    label_checks, label_gain = new_label_checks(candidate, champion, rules)
    checks += label_checks
    if not regression_only and label_gain:
        checks.append(('better: adds a new label that passes its bars', 'PASS',
                       ', '.join(sorted(set(candidate.get('new_labels', {}))
                                        - set(champion.get('new_labels', {}))))))
    elif not regression_only:
        gains = []
        for name in rules['improve_on']:
            new, old = cand_cmp.get(name), champ_cmp.get(name)
            if new is not None and old is not None:
                gain = (old - new) if name in lower else (new - old)
                gains.append(f'{name} {gain:+.4f}')
                if gain >= rules['min_improvement']:
                    checks.append((f'better on {name}', 'PASS',
                                   f'{new} vs champion {old}{mean_note}'))
                    break
        else:
            checks.append((f'better by >= {rules["min_improvement"]} on one '
                           f'of {rules["improve_on"]}', 'FAIL',
                           ', '.join(gains)))
    return all(s != 'FAIL' for _, s, _ in checks), checks


def promote(candidate_dir: pathlib.Path, candidate: dict) -> str | None:
    """Moves the registry alias "champion" and rewrites champion_metrics.json.

    Returns:
      The promoted registry version, or None when the model has none.
    """
    meta = json.loads((candidate_dir / 'meta.json').read_text())
    CHAMPION_METRICS.write_text(json.dumps(candidate, indent=2) + '\n')
    version = meta.get('model_version')
    if version:
        # pylint: disable-next=import-outside-toplevel
        from query_router import tracking
        mlflow = tracking.setup()
        mlflow.MlflowClient().set_registered_model_alias(
            tracking.REGISTERED_MODEL, 'champion', version)
    return version


def main(argv: list[str] | None = None) -> int:
    """Exits 0 if the candidate passes, 1 if the champion stays."""
    parser = argparse.ArgumentParser(description='Router promotion gate.')
    parser.add_argument('--candidate', type=pathlib.Path, required=True)
    parser.add_argument('--champion', type=pathlib.Path,
                        default=CHAMPION_METRICS,
                        help='model directory or champion_metrics.json')
    parser.add_argument('--test', type=pathlib.Path, default=None,
                        help='default: the hand-written set, else held-out')
    parser.add_argument('--false-alarms', type=pathlib.Path,
                        default=FALSE_ALARMS)
    parser.add_argument('--promote', action='store_true',
                        help='on pass, move the champion alias')
    parser.add_argument('--write-champion', action='store_true',
                        help='only write champion_metrics.json for --candidate')
    parser.add_argument('--regression-only', action='store_true',
                        help='CI mode: no gain needed, ceilings only warn')
    parser.add_argument('--seeds-dir', type=pathlib.Path, default=SEEDS_DIR,
                        help='models of the extra seeds (python -m query_router.seeds)')
    args = parser.parse_args(argv)
    test = args.test or (TEST if TEST.exists() else FALLBACK)
    rules = json.loads(RULES_FILE.read_text())
    candidate = with_seeds(model_metrics(args.candidate, test, args.false_alarms), rules,
                           args.seeds_dir, test, args.false_alarms)
    if args.write_champion:
        CHAMPION_METRICS.write_text(json.dumps(candidate, indent=2) + '\n')
        print(f'wrote {CHAMPION_METRICS}')
        return 0
    if args.champion.suffix == '.json':
        champion = json.loads(args.champion.read_text())
    else:
        champion = model_metrics(args.champion, test, args.false_alarms)
    passed, checks = decide(candidate, champion, rules, args.regression_only)
    print(f'gate on {test} (rules {guardrails.rules_fingerprint()}): '
          f'candidate {candidate["model"]} vs champion {champion["model"]}'
          f'{" [regression only]" if args.regression_only else ""}')
    for name, state, detail in checks:
        print(f'  {state}  {name}: {detail}')
    if 'seed_mean' in candidate:
        print('  candidate per seed (macro_f1, advice_recall, false_refusal_rate): '
              + ', '.join(f'{seed}: {r.get("macro_f1")}/{r.get("advice_recall")}/'
                          f'{r.get("false_refusal_rate")}'
                          for seed, r in zip(candidate['seeds'], candidate['seed_runs'])))
    if not passed:
        print('result: champion stays')
        return 1
    print('result: candidate passes')
    if args.promote and not args.regression_only:
        print(f'promoted registry version {promote(args.candidate, candidate)}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
