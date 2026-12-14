"""DAG tests for dags/vigil_md_acquisition.py (trigger_load wiring),
dags/vigil_md_load.py and dags/vigil_md_full_load.py.

Structure and task callables only. No dag.test(): the tasks call real scripts.
HTTP and GCS are faked (fake_gcp + FakeBucket). Subprocess checks use
--print-only, which makes no GCP call.
"""
import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

from tests.conftest import FakeBucket

ROOT = Path(__file__).resolve().parents[2]
DAGS = ROOT / "dags"
SOURCES = ["enforcement", "recall", "maude", "gudid", "pma"]
STEPS = ["unzip", "load_raw", "staging", "merge"]
LOAD_DAG_STEPS = ["unzip", "load_raw", "staging", "validate", "check", "merge"]
EVENT_STEPS = ["events_staging", "events_problems", "events_text"]     # MAUDE only, after merge


PREMARKET_SOURCES = ("gudid", "recall")                                # premarket step, after merge


def chain_steps(source):
    return (LOAD_DAG_STEPS + (EVENT_STEPS if source == "maude" else [])
            + (["premarket"] if source in PREMARKET_SOURCES else []))


@pytest.fixture(scope="module")
def dagbag():
    from airflow.models import DagBag
    return DagBag(dag_folder=str(DAGS))


def load_module(name):
    sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", DAGS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def acq():
    return load_module("vigil_md_acquisition")


@pytest.fixture
def full():
    return load_module("vigil_md_full_load")


@pytest.fixture
def load():
    return load_module("vigil_md_load")


def tasks(dag):
    return {t.task_id: t for t in dag.tasks}


def test_all_warehouse_dags_parse(dagbag):
    assert dagbag.import_errors == {}
    assert {"vigil_md_acquisition", "vigil_md_load", "vigil_md_full_load"} <= set(dagbag.dag_ids)


# ── vigil_md_acquisition ─────────────────────────────────────────────────────

def test_acquisition_schedule_is_unchanged(dagbag):
    dag = dagbag.get_dag("vigil_md_acquisition")
    assert "expression='0 6 * * *'" in repr(dag.timetable)
    assert dag.catchup is False and dag.max_active_runs == 1


def test_acquisition_branch_targets(dagbag):
    t = tasks(dagbag.get_dag("vigil_md_acquisition"))
    assert t["check_manifest"].downstream_task_ids == (
        {f"fetch.fetch_{s}" for s in SOURCES} | {"no_update", "trigger_load"})
    assert t["trigger_load"].upstream_task_ids == {"check_manifest", "log_summary"}


def test_acquisition_trigger_rules(dagbag):
    from airflow.task.trigger_rule import TriggerRule as TR
    t = tasks(dagbag.get_dag("vigil_md_acquisition"))
    assert t["validate_gcs"].trigger_rule == TR.NONE_FAILED_MIN_ONE_SUCCESS
    assert t["trigger_load"].trigger_rule == TR.NONE_FAILED_MIN_ONE_SUCCESS
    assert t["log_summary"].trigger_rule == TR.ALL_SUCCESS
    assert t["alert_on_failure"].trigger_rule == TR.ONE_FAILED
    assert "alert_on_failure" in t["trigger_load"].downstream_task_ids


def test_acquisition_has_no_warehouse_tasks(dagbag):
    t = tasks(dagbag.get_dag("vigil_md_acquisition"))
    assert not any(tid.startswith(("warehouse", "load.")) for tid in t)


def test_trigger_load_starts_the_loading_dag_once(dagbag):
    tl = tasks(dagbag.get_dag("vigil_md_acquisition"))["trigger_load"]
    assert tl.trigger_dag_id == "vigil_md_load"
    # ds when the run has a logical date, else the run's run_after date (CLI runs)
    assert tl.conf == {"ingest_date": "{{ ds if ds is defined else dag_run.run_after | ds }}"}
    assert tl.trigger_run_id == "acq__{{ run_id }}"
    assert tl.skip_when_already_exists is True     # a retried acquisition run does not load twice
    assert tl.wait_for_completion is False


def test_fetch_one_source_uses_incremental_mode(acq, monkeypatch):
    calls = []
    monkeypatch.setattr(acq, "run_script", lambda *a: calls.append(a))
    acq.fetch_one_source("maude")
    (args,) = calls
    assert args[args.index("--mode") + 1] == "incremental"


# ── check_manifest branch ────────────────────────────────────────────────────

STATE = {"openfda_enforcement_export_date": "E1", "openfda_recall_export_date": "R1",
         "openfda_event_export_date": "M1", "gudid_snapshot": "20261001"}
SAME = {"enforcement": "E1", "recall": "R1", "event": "M1"}


@pytest.fixture
def branch(acq, fake_gcp, monkeypatch):
    bucket = FakeBucket(acq.BUCKET)
    bucket.store["manifests/manifest_state.json"] = json.dumps(STATE).encode()
    client = fake_gcp.storage.Client.return_value
    client.bucket.return_value = bucket
    client.list_blobs.side_effect = bucket.client.list_blobs
    sent = []
    monkeypatch.setattr(acq, "send_email", lambda subject, html: sent.append(html) or True)

    def run(dates, snapshot, pending=False, link=None, rss=None, state=None, pma_loaded=False):
        if state is not None:
            bucket.store["manifests/manifest_state.json"] = json.dumps(state).encode()
        if pma_loaded:
            bucket.store["manifests/partitions/pma.json"] = b"{}"
        if pending:
            bucket.store["manifests/pending/maude/20261024T060000Z.json"] = b"[]"
        link = link or f"https://accessgudid.nlm.nih.gov/x/gudid_full_release_{snapshot}.zip"
        manifest = {"results": {"device": {e: {"export_date": d} for e, d in dates.items()}}}

        def get(url, timeout=None):
            if "download.json" in url:
                return types.SimpleNamespace(json=lambda: manifest)
            if rss == "timeout":                        # NLM does not answer (2026-12-04)
                raise TimeoutError("read timed out")
            if rss == "504":                            # NLM answers with an error page
                return types.SimpleNamespace(status_code=504, content=b"<html>Gateway Timeout</html>")
            return types.SimpleNamespace(
                status_code=200,
                content=f"<rss><channel><item><link>{link}</link></item></channel></rss>".encode())
        monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=get))
        return acq.check_manifest()
    run.sent = sent
    return run


def test_branch_fetches_only_changed_sources(branch):
    assert branch(dict(SAME, event="M2"), "20261001") == ["fetch.fetch_maude", "trigger_load"]


def test_branch_includes_gudid_on_new_snapshot(branch):
    assert branch(dict(SAME, recall="R2"), "20261101") == [
        "fetch.fetch_recall", "fetch.fetch_gudid", "trigger_load"]


def test_branch_triggers_load_for_pending_files(branch):
    assert branch(SAME, "20261001", pending=True) == "trigger_load"


def test_branch_no_update(branch):
    assert branch(SAME, "20261001") == "no_update"


def test_branch_skips_pma_before_its_first_full_load(branch, caplog):
    """No openfda_pma_export_date yet: fetching PMA incrementally would fail (no partition state)."""
    caplog.set_level("WARNING")
    assert branch(dict(SAME, pma="P2"), "20261001") == "no_update"
    assert "PMA is not loaded (no openfda_pma_export_date" in caplog.text
    assert len(branch.sent) == 1                      # e-mailed every run until loaded


def test_branch_skips_pma_whose_full_load_failed_after_the_fetch(branch, caplog):
    """Export date saved, RAW load never committed (no partition state): skipped and e-mailed,
    instead of failing days later in fetch_pma with "No partition state"."""
    caplog.set_level("WARNING")
    STATE_PMA = dict(STATE, openfda_pma_export_date="P1")
    assert branch(dict(SAME, pma="P2"), "20261001", state=STATE_PMA) == "no_update"
    assert "RAW load never finished" in caplog.text and len(branch.sent) == 1


def test_branch_fetches_pma_once_loaded(branch, acq):
    STATE_PMA = dict(STATE, openfda_pma_export_date="P1")
    assert branch(dict(SAME, pma="P2"), "20261001", state=STATE_PMA, pma_loaded=True) == [
        "fetch.fetch_pma", "trigger_load"]
    assert branch(dict(SAME, pma="P1"), "20261001", state=STATE_PMA) == "no_update"
    assert branch.sent == []


def test_branch_works_when_openfda_lists_no_pma(branch, caplog):
    caplog.set_level("WARNING")
    assert branch(SAME, "20261001", state=dict(STATE, openfda_pma_export_date="P1"),
                  pma_loaded=True) == "no_update"
    assert "lists no device.pma" in caplog.text


def test_branch_raises_without_a_dated_gudid_release(branch):
    """No guessed snapshot (docs/issue.md #6): the task fails instead of re-fetching GUDID daily."""
    with pytest.raises(RuntimeError, match="No GUDID full release"):
        branch(SAME, None, link="https://accessgudid.nlm.nih.gov/x/gudid_full_release.zip")


# ── log_summary ──────────────────────────────────────────────────────────────

def test_log_summary_counts_only_the_newest_export(acq, fake_gcp, caplog):
    """docs/issue.md #9: older export folders are not counted."""
    bucket = FakeBucket(acq.BUCKET)
    bucket.store.update({
        "raw/event/2026-11-02/2020q1/a.zip": b"x" * 10,
        "raw/event/2026-11-03/2020q1/a.zip": b"x" * 20,
        "raw/event/2026-11-03/2020q2/b.zip": b"x" * 30,
        "raw/event/2026-11-03/2020q2/b.json": b"x" * 99,    # not a zip
        "raw/gudid/20261001/g_20261001.zip": b"x" * 40,
        "raw/gudid/20261102/g_20261102.zip": b"x" * 50,
    })
    fake_gcp.storage.Client.return_value.list_blobs.side_effect = bucket.client.list_blobs
    caplog.set_level("INFO")
    acq.log_summary()
    lines = {r.getMessage().split()[0]: r.getMessage().split() for r in caplog.records
             if r.getMessage().split() and "zip" in r.getMessage()}
    assert lines["maude_event"][1:3] == ["2026-11-03", "2"]
    assert lines["gudid"][1:3] == ["20261102", "1"]
    assert lines["enforcement"][1:3] == ["-", "0"]
    assert lines["pma"][1:3] == ["-", "0"]
    assert lines["TOTAL"][1] == "3"


# ── script arguments (accepted by each script's argparse) ────────────────────

def run_print_only(args):
    return subprocess.run([sys.executable, *args, "--print-only"], cwd=ROOT,
                          capture_output=True, text=True)


@pytest.mark.parametrize("step", STEPS + EVENT_STEPS)
def test_warehouse_args_parse(load, step):
    args = load.warehouse_args(step, "maude", "2026-10-25")
    r = run_print_only(args)
    assert r.returncode == 0, r.stderr[-500:]
    if step in ("unzip", "load_raw"):
        assert args[args.index("--scope") + 1] == "changed"


@pytest.mark.parametrize("step, rebuild", [(s, False) for s in STEPS + EVENT_STEPS] + [("merge", True)])
def test_full_load_args_parse(full, step, rebuild):
    args = full.full_load_args(step, "maude", "2026-10-25", rebuild)
    r = run_print_only(args)
    assert r.returncode == 0, r.stderr[-500:]
    if rebuild:
        assert "REBUILD script" in r.stdout


def test_full_load_args_modes(full):
    for step in ("unzip", "load_raw"):
        args = full.full_load_args(step, "x", "D")
        assert args[args.index("--scope") + 1] == "all"
    assert full.full_load_args("load_raw", "x", "D")[-2:] == ["--mode", "full"]
    assert "--rebuild" not in full.full_load_args("merge", "x", "D")


# ── vigil_md_load ────────────────────────────────────────────────────────────

def test_load_dag_is_triggered_only(dagbag):
    dag = dagbag.get_dag("vigil_md_load")
    assert type(dag.timetable).__name__ == "NullTimetable"
    assert dag.catchup is False and dag.max_active_runs == 1
    assert "ingest_date" in dag.params


@pytest.mark.parametrize("source", SOURCES)
def test_load_dag_chain(dagbag, source):
    t = tasks(dagbag.get_dag("vigil_md_load"))
    chain = [f"load.{step}_{source}" for step in chain_steps(source)]
    assert t[chain[0]].upstream_task_ids == set()          # chains start the run
    for up, down in zip(chain, chain[1:]):
        assert t[down].upstream_task_ids == {up}
    # pools and priorities: see test_pools_and_priorities
    # TaskGroup >> alert links the chain's last task; ONE_FAILED also counts upstream_failed
    assert "alert_on_failure" in t[chain[-1]].downstream_task_ids


@pytest.mark.parametrize("context, expected", [
    ({"dag_run": types.SimpleNamespace(conf={"ingest_date": "2026-10-25"}), "ds": "2026-10-30"},
     "2026-10-25"),                                                    # trigger_load conf wins
    ({"params": {"ingest_date": "2026-10-24"}, "ds": "2026-10-30"}, "2026-10-24"),   # manual param
    ({"params": {"ingest_date": None}, "ds": "2026-10-30"}, "2026-10-30"),           # run's date
])
def test_resolve_ingest_date(load, context, expected):
    assert load.resolve_ingest_date(context) == expected


@pytest.mark.parametrize("context", [{}, {"params": {"ingest_date": "25/10/2026"}}])
def test_resolve_ingest_date_rejects_missing_or_bad(load, context):
    with pytest.raises(ValueError):
        load.resolve_ingest_date(context)


def test_load_step_uses_the_triggered_ingest_date(load, monkeypatch):
    calls = []
    monkeypatch.setattr(load, "run_script", lambda *a: calls.append(a))
    load.run_load_step("staging", "maude",
                       dag_run=types.SimpleNamespace(conf={"ingest_date": "2026-10-25"}), ds="2026-10-30")
    (args,) = calls
    assert args[args.index("--ingest-date") + 1] == "2026-10-25"


# ── vigil_md_full_load ───────────────────────────────────────────────────────

def test_full_load_is_manual_with_params(dagbag):
    dag = dagbag.get_dag("vigil_md_full_load")
    assert type(dag.timetable).__name__ == "NullTimetable"
    assert dag.catchup is False and dag.max_active_runs == 1
    assert dag.params["sources"] == SOURCES
    assert dag.params["refetch"] is False and dag.params["rebuild_prod"] is False


@pytest.mark.parametrize("source", SOURCES)
def test_full_load_chain(dagbag, source):
    t = tasks(dagbag.get_dag("vigil_md_full_load"))
    assert t["guard_no_acquisition_run"].downstream_task_ids == {"refetch", "alert_on_failure",
                                                             "mark_run_failed"}
    chain = [f"load.{step}_{source}" for step in chain_steps(source)]
    assert t[chain[0]].upstream_task_ids == {"refetch"}
    for up, down in zip(chain, chain[1:]):
        assert t[down].upstream_task_ids == {up}
    assert t["refetch"].pool == "vigil_warehouse"   # writes the shared state files
    assert "alert_on_failure" in t[chain[-1]].downstream_task_ids


@pytest.mark.parametrize("params", [{"sources": []}, {"sources": ["maude", "nope"]}, {}])
def test_selected_sources_rejects_bad_params(full, params):
    with pytest.raises(ValueError):
        full.selected_sources(params)


class FakeTI:
    """running: {dag_id: number of runs in progress}."""
    def __init__(self, running=None):
        self.running, self.calls = running or {}, []

    def get_dr_count(self, dag_id, states=None):
        self.calls.append((dag_id, states))
        return self.running.get(dag_id, 0)


def test_guard_passes_when_no_daily_run(full):
    ti = FakeTI()
    full.guard_no_acquisition_run(ti=ti, params={"sources": ["maude"]})
    assert ti.calls == [("vigil_md_acquisition", ["running", "queued"]),
                        ("vigil_md_load", ["running", "queued"])]


@pytest.mark.parametrize("dag_id", ["vigil_md_acquisition", "vigil_md_load"])
def test_guard_fails_when_a_daily_dag_runs(full, dag_id):
    with pytest.raises(RuntimeError, match=f"{dag_id} has 1 run"):
        full.guard_no_acquisition_run(ti=FakeTI({dag_id: 1}), params={"sources": ["maude"]})


@pytest.fixture
def recorded(full, monkeypatch):
    calls = []
    monkeypatch.setattr(full, "run_script", lambda *a: calls.append(a))
    return calls


def test_refetch_false_fetches_nothing(full, recorded):
    full.refetch(params={"refetch": False, "sources": ["maude"]})
    assert recorded == []


def test_refetch_true_uses_full_mode_per_source(full, recorded):
    full.refetch(params={"refetch": True, "sources": ["maude", "gudid"]})
    assert [c[c.index("--source") + 1] for c in recorded] == ["maude", "gudid"]
    assert all(c[c.index("--mode") + 1] == "full" for c in recorded)


def test_unselected_source_is_skipped(full, recorded):
    from airflow.sdk.exceptions import AirflowSkipException
    with pytest.raises(AirflowSkipException):
        full.run_load_step("unzip", "recall", params={"sources": ["maude"]}, ds="2026-10-25")
    assert recorded == []


def test_rebuild_flags_only_on_merge(full, recorded):
    p = {"sources": ["maude"], "rebuild_prod": True}
    full.run_load_step("merge", "maude", params=p, ds="2026-10-25")
    full.run_load_step("staging", "maude", params=p, ds="2026-10-25")
    merge, staging = recorded
    assert "--rebuild" in merge and "--yes-rebuild" in merge and "2026-10-25" in merge
    assert "--rebuild" not in staging


def test_full_load_check_args(full):
    v = full.full_load_args("validate", "recall", "2026-10-26")
    assert v[0] == "scripts/validation/run_validation.py"
    assert "--values" in v and "2026-10-26" in v and "recall" in v
    c = full.full_load_args("check", "recall", "2026-10-26")
    assert c[0] == "scripts/warehouse/check_staging.py" and "--values" not in c


# ── Pools and priorities ──────────────────────────────────────────────────────
PRIORITY = {"pma": 5, "enforcement": 4, "recall": 3, "gudid": 2, "maude": 1}
EXPECTED_POOL = {"unzip": "vigil_upload", "validate": "default_pool", "check": "default_pool",
                 "load_raw": "vigil_warehouse", "staging": "vigil_warehouse",
                 "merge": "vigil_warehouse", "events_staging": "vigil_warehouse",
                 "events_problems": "vigil_warehouse", "events_text": "vigil_warehouse",
                 "premarket": "vigil_warehouse"}


def _rule_name(task):
    rule = task.weight_rule
    return (rule if isinstance(rule, str) else type(rule).__name__).lower()


@pytest.mark.parametrize("dag_id", ["vigil_md_load", "vigil_md_full_load"])
def test_pools_and_priorities(dagbag, dag_id):
    t = tasks(dagbag.get_dag(dag_id))
    for source in SOURCES:
        for step in chain_steps(source):
            task = t[f"load.{step}_{source}"]
            assert task.pool == EXPECTED_POOL[step], task.task_id
            assert task.priority_weight == PRIORITY[source], task.task_id
            assert "upstream" in _rule_name(task), task.task_id


@pytest.mark.parametrize("dag_id", ["vigil_md_load", "vigil_md_full_load"])
def test_effective_priorities_finish_small_sources_first(dagbag, dag_id):
    # Effective priority under weight_rule="upstream", as Airflow documents it:
    # the task's own priority_weight plus that of all its upstream ancestors.
    # (Airflow 3 computes it in the scheduler; the DAG-file operators do not
    # expose it.) The "after" Gantt run checks the scheduler's actual order.
    dag = dagbag.get_dag(dag_id)

    def w(tid):
        task = dag.get_task(f"load.{tid}")
        ancestors, todo = set(), list(task.upstream_list)
        while todo:
            a = todo.pop()
            if a.task_id not in ancestors:
                ancestors.add(a.task_id)
                todo.extend(a.upstream_list)
        return task.priority_weight + sum(dag.get_task(a).priority_weight for a in ancestors)
    # uploads in source order (PMA first: one small file)
    assert (w("unzip_pma") > w("unzip_enforcement") > w("unzip_recall") > w("unzip_gudid")
            > w("unzip_maude"))
    assert w("merge_pma") > w("load_raw_enforcement")
    # a started source's next step beats the next source's earlier steps
    assert w("load_raw_enforcement") > w("unzip_recall") > w("unzip_gudid")
    assert w("merge_enforcement") > w("load_raw_recall")
    assert w("merge_recall") > w("load_raw_gudid")




@pytest.mark.parametrize("dag_id", ["vigil_md_load", "vigil_md_full_load"])
def test_event_steps_only_in_the_maude_chain(dagbag, dag_id):
    ids = set(tasks(dagbag.get_dag(dag_id)))
    for source in SOURCES:
        present = {f"load.{e}_{source}" in ids for e in EVENT_STEPS}
        assert present == {source == "maude"}, source
    t = tasks(dagbag.get_dag(dag_id))
    assert t["load.events_staging_maude"].upstream_task_ids == {"load.merge_maude"}


def test_event_step_args(load, full):
    for mod, args in ((load, load.warehouse_args("events_text", "maude", "2026-11-03")),
                      (full, full.full_load_args("events_text", "maude", "2026-11-03"))):
        assert args[0] == "scripts/warehouse/build_maude_events.py", mod
        assert args[args.index("--step") + 1] == "text"
        assert args[args.index("--ingest-date") + 1] == "2026-11-03"


@pytest.mark.parametrize("dag_id", ["vigil_md_load", "vigil_md_full_load"])
def test_summaries_run_after_every_chain_even_if_one_failed(dagbag, dag_id):
    t = tasks(dagbag.get_dag(dag_id))
    s = t["build_summaries"]
    leaves = {f"load.{chain_steps(src)[-1]}_{src}" for src in SOURCES}
    assert s.upstream_task_ids == leaves
    assert "alert_on_failure" in s.downstream_task_ids
    assert s.pool == "vigil_warehouse"
    assert str(s.trigger_rule).lower().endswith("all_done")


def test_summary_args(load, full):
    from vigil_checks import summary_args
    assert summary_args("p") == ["scripts/warehouse/build_summaries.py", "--project", "p", "--if-changed",
                                 "--model-links"]
    assert "--if-changed" not in summary_args("p", if_changed=False)
    r = run_print_only(summary_args("vigil-md-1792696816"))
    assert r.returncode == 0 and r.stdout.count("CREATE OR REPLACE TABLE") == 8, r.stderr[-300:]
    assert "vigil_md_prod.link_maude_gudid_model" in r.stdout
    assert "vigil_md_prod.entity_premarket" in r.stdout          # the PMA branch's 8th table


def test_model_links_in_summaries_only_for_switched_on_datasets(load, full):
    # A dataset gets model links only once the chatbot that labels them is deployed for it
    # (vigil_checks): prod since 2026-12-02, dev from the start; any other dataset stays UDI-only.
    from vigil_checks import MODEL_LINK_SUMMARY_DATASETS, summary_args
    assert MODEL_LINK_SUMMARY_DATASETS == {"vigil_md_dev", "vigil_md_prod"}
    assert summary_args("p")[-1] == "--model-links"                            # daily / full load
    assert summary_args("p", dataset="vigil_md_prod")[-1] == "--model-links"   # matching on prod
    assert "--model-links" not in summary_args("p", dataset="vigil_md_dev_small")
    assert summary_args("p", dataset="vigil_md_dev")[-1] == "--model-links"
    r = run_print_only(summary_args("vigil-md-1792696816", dataset="vigil_md_dev"))
    assert r.returncode == 0 and "vigil_md_dev.link_maude_gudid_model" in r.stdout, r.stderr[-300:]


def test_daily_summaries_skip_unchanged_sources_and_full_load_always_builds(load, full, monkeypatch):
    calls = []
    for mod in (load, full):
        monkeypatch.setattr(mod, "run_script", lambda *a: calls.append(a))
    load.build_summaries()
    full.build_summaries()
    assert "--if-changed" in calls[0] and "--if-changed" not in calls[1]


def test_trigger_load_date_works_without_logical_date():
    # A run started from the CLI has no logical date, so plain {{ ds }} is
    # undefined there; the template falls back to the run's run_after date.
    src = (DAGS / "vigil_md_acquisition.py").read_text()
    assert "{{ ds }}" not in src
    assert "ds if ds is defined else dag_run.run_after | ds" in src


@pytest.mark.parametrize("dag_id", ["vigil_md_load", "vigil_md_full_load"])
def test_links_run_after_every_chain_even_if_one_failed(dagbag, dag_id):
    t = tasks(dagbag.get_dag(dag_id))
    s = t["build_links"]
    leaves = {f"load.{chain_steps(src)[-1]}_{src}" for src in SOURCES}
    assert s.upstream_task_ids == leaves
    assert "alert_on_failure" in s.downstream_task_ids
    assert s.pool == "vigil_warehouse"
    assert str(s.trigger_rule).lower().endswith("all_done")


def test_links_args(load, full):
    from vigil_checks import links_args
    assert links_args("p") == ["scripts/warehouse/build_links.py", "--project", "p", "--if-changed"]
    assert "--if-changed" not in links_args("p", if_changed=False)
    r = run_print_only(links_args("vigil-md-1792696816"))
    assert r.returncode == 0 and "CREATE OR REPLACE VIEW" in r.stdout, r.stderr[-300:]


def test_daily_links_skip_unchanged_sources_and_full_load_always_builds(load, full, monkeypatch):
    calls = []
    for mod in (load, full):
        monkeypatch.setattr(mod, "run_script", lambda *a: calls.append(a))
    load.build_links()
    full.build_links()
    assert "--if-changed" in calls[0] and "--if-changed" not in calls[1]


@pytest.mark.parametrize("dag_id", ["vigil_md_load", "vigil_md_full_load"])
def test_a_failed_chain_fails_the_run(dagbag, dag_id):
    # build_summaries / build_links (all_done) and the alert succeed after a failed chain;
    # mark_run_failed is a last task that fails then, so the run is "failed" (2026-11-17).
    t = tasks(dagbag.get_dag(dag_id))
    m = t["mark_run_failed"]
    assert m.python_callable.__name__ == "mark_run_failed"
    assert str(m.trigger_rule).lower().endswith("one_failed")
    assert m.downstream_task_ids == set()
    assert m.upstream_task_ids == t["alert_on_failure"].upstream_task_ids
    assert {"build_summaries", "build_links"} <= m.upstream_task_ids
    for src in SOURCES:
        assert f"load.{chain_steps(src)[-1]}_{src}" in m.upstream_task_ids


@pytest.mark.parametrize("rss", ["timeout", "504"])
def test_an_unreachable_gudid_feed_does_not_block_openfda(branch, rss, caplog):
    """2026-12-04: NLM timed out and the run failed, so a new openFDA recall export was not fetched.
    Now GUDID counts as unchanged for that run and the openFDA change is still fetched."""
    assert branch(dict(SAME, recall="R2"), "20261201", rss=rss) == ["fetch.fetch_recall", "trigger_load"]
    assert "GUDID feed unreachable" in caplog.text


@pytest.mark.parametrize("rss", ["timeout", "504"])
def test_an_unreachable_gudid_feed_alone_is_no_update(branch, rss):
    assert branch(SAME, "20261201", rss=rss) == "no_update"


@pytest.mark.parametrize("dag_id", ["vigil_md_load", "vigil_md_full_load"])
def test_premarket_step_ends_the_gudid_and_recall_chains(dagbag, dag_id):
    t = tasks(dagbag.get_dag(dag_id))
    for source in SOURCES:
        has = f"load.premarket_{source}" in t
        assert has == (source in PREMARKET_SOURCES), source
        if has:
            assert t[f"load.premarket_{source}"].upstream_task_ids == {f"load.merge_{source}"}


def test_premarket_args(load, full):
    want = ["scripts/warehouse/build_premarket.py", "--project", load.PROJECT,
            "--source", "recall", "--ingest-date", "2026-12-13"]
    assert load.warehouse_args("premarket", "recall", "2026-12-13") == want
    assert full.full_load_args("premarket", "recall", "2026-12-13") == want
