"""Builds the router's monitoring baseline from a labelled test set (no BigQuery, no cost).

  python -m monitoring.baseline                                   # models/baseline, v2 test set
  python -m monitoring.baseline --model-dir models/published      # the router Cloud Run serves
  python -m monitoring.baseline --from-events reference.jsonl      # a window of real traffic
  python -m monitoring.baseline --from-bigquery --days 28 --estimate-only   # dry run: GB only
  python -m monitoring.baseline --from-bigquery --days 28          # read the window (<= --max-gb)

Two kinds of baseline:
  test set         (bootstrap, before there is traffic) the router run on the hand-written test
                   set. That set is about 40% medical-advice questions by design, so real traffic
                   will differ on the refusal share; use it only until there is traffic.
  reference window (production) the events of a period judged normal, e.g. the first 2-4 weeks
                   after launch. Drift then means "different from normal use".
The drift check compares live events with the baseline's router only (rules fingerprint, and
the published model version when the baseline names one), so rebuild the baseline whenever a new
router is published. A reference window needs at least thresholds.json min_events events of one
router; with fewer, nothing is written.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from query_router.predict import QueryRouter

from . import drift, stats

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / "data" / "test" / "handwritten_test_v2.jsonl"
DEFAULT_MODEL = ROOT / "models" / "baseline"
DEFAULT_OUT = ROOT / "monitoring" / "baseline.json"


def record(router: QueryRouter, question: str) -> dict:
    """The monitoring record of one question (the fields an event carries)."""
    out = router.classify(question)
    return {"labels": out["labels"], "reply_kind": out["reply_kind"], "unclear": out["unclear"],
            "top_score": max(out["scores"].values()) if out["scores"] else None,
            "unknown_word_share": out["unknown_word_share"],
            "question_words": len(question.split())}


def build(router: QueryRouter, questions: list[str], meta: dict) -> dict:
    return {"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "rules_fingerprint": meta.get("rules_fingerprint"),
            "model_version": meta.get("model_version"),
            "approved_model_version": meta.get("approved_model_version"),
            "data": meta.get("data"),
            "profile": stats.profile([record(router, q) for q in questions])}


def from_events(events: list[dict], source: str) -> dict:
    """A reference-window baseline: the events of the most common router (drift.router_key:
    rules fingerprint and approved model version) in the window. model_version lists the
    published versions (redeploys) those events came from."""
    keys = [drift.router_key(e) for e in events]
    if not keys:
        raise SystemExit("no monitoring events in the window")
    fp, approved = max(set(keys), key=lambda k: (keys.count(k), str(k)))
    same = [e for e, k in zip(events, keys) if k == (fp, approved)]
    return {"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "rules_fingerprint": fp,
            "approved_model_version": approved,
            "model_version": sorted({str(e.get("model_version")) for e in same}),
            "data": f"events:{source}",
            "profile": stats.profile([stats.record_from_event(e) for e in same])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model-dir", type=Path, default=DEFAULT_MODEL)
    ap.add_argument("--data", type=Path, default=DEFAULT_DATA)
    ap.add_argument("--from-events", type=Path,
                    help="build from monitoring events (a reference window) instead of a test set")
    ap.add_argument("--from-bigquery", action="store_true",
                    help="build from the events in vigil_md_monitoring (a reference window)")
    ap.add_argument("--days", type=int, default=28, help="window for --from-bigquery")
    ap.add_argument("--max-gb", type=float, default=0.1, help="byte cap for --from-bigquery")
    ap.add_argument("--estimate-only", action="store_true",
                    help="with --from-bigquery: dry run, print the GB, read nothing")
    ap.add_argument("--thresholds", type=Path, default=drift.DEFAULT_LIMITS)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args(argv)

    if args.from_bigquery:
        from . import bq_events
        try:
            if args.estimate_only:
                print(f"dry run: the last {args.days} days of events would scan "
                      f"{bq_events.estimate_gb(args.days):.6f} GB (cap {args.max_gb} GB); "
                      f"nothing read")
                return 0
            events, info = bq_events.read_window(args.days, max_gb=args.max_gb)
        except (bq_events.NoEventsTable, bq_events.BudgetExceeded) as e:
            print(f"error: {e}")
            return 1
        print(f"read {len(events)} events, billed {info['billed_gb']} GB")
        return _write_reference(events, f"bigquery:{info['table']}:last {args.days} days",
                                args.out, args.thresholds)
    if args.from_events:
        return _write_reference(drift.read_events(args.from_events), str(args.from_events),
                                args.out, args.thresholds)
    router = QueryRouter.load(args.model_dir)
    meta = json.loads((args.model_dir / "meta.json").read_text())
    manifest_file = args.model_dir / "manifest.json"
    manifest = json.loads(manifest_file.read_text()) if manifest_file.exists() else {}
    version, approved = manifest.get("version"), manifest.get("approved_model_version")
    questions = [json.loads(line)["text"] for line in args.data.read_text().splitlines()
                 if line.strip()]
    try:
        data = str(args.data.resolve().relative_to(ROOT))
    except ValueError:
        data = str(args.data)
    base = build(router, questions, {"rules_fingerprint": meta.get("rules_fingerprint"),
                                     "model_version": version,
                                     "approved_model_version": None if approved is None
                                     else str(approved), "data": data})
    args.out.write_text(json.dumps(base, indent=2) + "\n")
    p = base["profile"]
    print(f"baseline: {p['n']} questions, refusal share {p['refusal_share']}, unclear share "
          f"{p['unclear_share']}, rules {base['rules_fingerprint']} -> {args.out}")
    return 0


def _write_reference(events: list[dict], source: str, out: Path, thresholds: Path) -> int:
    """Writes a reference-window baseline; with fewer than min_events events of its router,
    writes nothing and returns 2 (no decision, as the drift check)."""
    base = from_events(events, source)
    n, need = base["profile"]["n"], json.loads(thresholds.read_text())["min_events"]
    who = (f"router {base['rules_fingerprint']} (approved model "
           f"{base['approved_model_version'] or 'not recorded'}; published versions "
           f"{', '.join(base['model_version'])})")
    if n < need:
        print(f"not written: {n} events of {who}, fewer than min_events {need}")
        return drift.EXIT_NO_DECISION
    out.write_text(json.dumps(base, indent=2) + "\n")
    print(f"baseline: {n} events of {who}, refusal share {base['profile']['refusal_share']} "
          f"-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
