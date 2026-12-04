"""Tests for picking up the newest published model bundle (Model Deployment guidelines 5.4):
the version pick and the sha256 check in vigil_checks. No network: files are written to tmp_path.
"""
import hashlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dags"))

import vigil_checks as C  # noqa: E402


# ── newest_version ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("names, expected", [
    (["v1.0.0", "v1.1.0", "v1.1.2"], "v1.1.2"),
    (["v1.1.9", "v1.1.10"], "v1.1.10"),            # numbers, not text: "v1.1.10" < "v1.1.9" as text
    (["v1.1.2", "v2.0.0", "v1.9.9"], "v2.0.0"),
    (["v0.0.1"], "v0.0.1"),                        # first version of a test package
    (["latest", "v1.1.0", "1.2.0", "v1.2"], "v1.1.0"),   # other forms are ignored
    ([], None),
    (["latest"], None),
])
def test_newest_version(names, expected):
    assert C.newest_version(names) == expected


def test_versions_newest_first():
    assert C.versions_newest_first(["v1.1.9", "latest", "v1.1.10", "v1.0.0"]) == ["v1.1.10", "v1.1.9", "v1.0.0"]


# ── bundle_decisions and bundle_to_use ───────────────────────────────────────

def _decisions(table: dict):
    asked = []
    return asked, lambda v: asked.append(v) or table[v]


@pytest.mark.parametrize("table, expected", [
    ({"v1.0.0": "A", "v1.1.0": "B", "v1.1.1": "B", "v1.1.2": "B"}, "v1.1.0"),   # the registry on 2026-11-28
    ({"v1.1.0": "B", "v1.1.2": "B", "v1.1.3": "C"}, "v1.1.3"),                  # a new model is taken
    ({"v1.1.0": "B", "v1.1.3": "C", "v1.1.4": "B"}, "v1.1.4"),                  # B again after C: the walk stops at C
    ({"v1.1.0": "B", "v1.1.1": None, "v1.1.2": "B"}, "v1.1.2"),                 # unknown in between: stop there
    ({"v1.1.0": "B", "v1.1.2": None}, "v1.1.2"),                                # newest unknown: the newest
    ({"v1.1.0": "B"}, "v1.1.0"),
])
def test_bundle_to_use(table, expected):
    _, decisions_of = _decisions(table)
    assert C.bundle_to_use(list(table), decisions_of) == expected


def test_bundle_to_use_stops_reading_at_the_first_difference():
    asked, decisions_of = _decisions({"v0.9.0": "X", "v1.0.0": "A", "v1.1.0": "B", "v1.1.2": "B"})
    assert C.bundle_to_use(["v0.9.0", "v1.0.0", "v1.1.0", "v1.1.2"], decisions_of) == "v1.1.0"
    assert asked == ["v1.1.2", "v1.1.0", "v1.0.0"]                  # v0.9.0 is never read


def test_bundle_to_use_without_versions():
    assert C.bundle_to_use([], lambda v: pytest.fail("not called")) is None


def test_bundle_decisions_and_publish_py_agree():
    # sync_bundle must call "the same model" exactly what ci/publish.py refuses to publish again
    import importlib.util
    path = ROOT.parent / "Model-Development" / "matching" / "ci" / "publish.py"
    spec = importlib.util.spec_from_file_location("matching_publish_under_test", path)
    publish = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(publish)
    manifest = {"sha256": {"model.json": "aa", "tfidf.pkl": "bb", "meta.json": "cc"}}
    for meta in ({"cutoff": 0.6179, "ie_gate": "e6_e3b_c1"}, {"cutoff": 0.5}, {}):
        assert C.bundle_decisions(manifest, meta) == publish.decisions(manifest, meta)


def test_bundle_decisions_without_model_files_is_unknown():
    assert C.bundle_decisions({"sha256": {"model.json": "aa"}}, {"cutoff": 0.6}) is None
    assert C.bundle_decisions({}, {}) is None


# ── bundle_problems ──────────────────────────────────────────────────────────

def _make_bundle(folder: Path) -> dict:
    """Write the four bundle files and return a matching manifest."""
    folder.mkdir(parents=True, exist_ok=True)
    sha = {}
    for name in C.BUNDLE_FILES:
        data = f"contents of {name}".encode()
        (folder / name).write_bytes(data)
        sha[name] = hashlib.sha256(data).hexdigest()
    return {"version": "v1.1.3", "sha256": sha}


def test_a_complete_bundle_has_no_problems(tmp_path):
    manifest = _make_bundle(tmp_path / "b")
    assert C.bundle_problems(tmp_path / "b", manifest) == []


def test_a_changed_file_is_found(tmp_path):
    manifest = _make_bundle(tmp_path / "b")
    (tmp_path / "b" / "tfidf.pkl").write_bytes(b"something else")
    assert C.bundle_problems(tmp_path / "b", manifest) == ["tfidf.pkl: sha256 differs from manifest.json"]


def test_a_missing_file_is_found(tmp_path):
    manifest = _make_bundle(tmp_path / "b")
    (tmp_path / "b" / "model.json").unlink()
    assert C.bundle_problems(tmp_path / "b", manifest) == ["model.json: missing"]


def test_a_manifest_that_leaves_out_a_file_is_a_problem(tmp_path):
    manifest = _make_bundle(tmp_path / "b")
    del manifest["sha256"]["tfidf.pkl"]       # unchecked files must not be used
    assert C.bundle_problems(tmp_path / "b", manifest) == ["tfidf.pkl: not listed in manifest.json"]


def test_a_manifest_without_hashes_fails_every_file(tmp_path):
    _make_bundle(tmp_path / "b")
    assert len(C.bundle_problems(tmp_path / "b", {})) == len(C.BUNDLE_FILES)


# ── bundle_files ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("listed, extra", [
    (list(C.BUNDLE_FILES), []),                                              # v1.1.3 and older
    ([*C.BUNDLE_FILES, "champion_metrics.json"], ["champion_metrics.json"]),  # from 2026-12-03 on (T2)
    (["champion_metrics.json", "z.txt", "a.json"], ["a.json", "champion_metrics.json", "z.txt"]),
    (["../escape.json", "sub/file.json", ".hidden", ""], []),                 # not plain file names
])
def test_bundle_files_are_the_four_and_every_other_listed_file(listed, extra):
    assert C.bundle_files({"sha256": dict.fromkeys(listed, "x")}) == [*C.BUNDLE_FILES, *extra]


@pytest.mark.parametrize("manifest", [{}, {"sha256": {}}, None, []])
def test_bundle_files_without_a_usable_manifest_are_the_four(manifest):
    assert C.bundle_files(manifest) == list(C.BUNDLE_FILES)


# ── sync_bundle (Artifact Registry replaced by a fake) ───────────────────────

import json  # noqa: E402

import vigil_helpers as H  # noqa: E402


class FakeResponse:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code, self._body, self.content = status, body, content

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeRegistry:
    """Answers like Artifact Registry. versions: {version: {file name: bytes}}.
    down=True: every call fails, like a laptop without network."""

    def __init__(self, versions, down=False, corrupt=None, pages=1):
        self.versions, self.down, self.corrupt, self.pages = versions, down, corrupt, pages
        self.downloads = []                   # file ids asked for

    def get(self, url, params=None, timeout=None):
        if self.down:
            raise ConnectionError("network is unreachable")
        if url.endswith("/versions"):
            names = [f".../versions/{v}" for v in self.versions]
            page = int((params or {}).get("pageToken", 0))
            per = -(-len(names) // self.pages)          # split into self.pages pages
            body = {"versions": [{"name": n} for n in names[page * per:(page + 1) * per]]}
            if page + 1 < self.pages:
                body["nextPageToken"] = str(page + 1)
            return FakeResponse(body=body)
        file_id = url.rsplit("/files/", 1)[1].removesuffix(":download").replace("%3A", ":")
        self.downloads.append(file_id)
        _, version, name = file_id.split(":")
        data = self.versions[version].get(name)
        if data is None:
            return FakeResponse(status=404)
        if self.corrupt == name:
            data = b"not what the manifest says"
        return FakeResponse(content=data)


def _published(version: str, model: str | None = None, gate: str = "e6_e3b_c1", extra: dict | None = None) -> dict:
    """The files of one published bundle, with a manifest that matches them. model: the name of the
    model and encoder files' contents (default: the version, so every version is another model);
    two versions with the same model and gate decide alike."""
    model = model or version
    files = {"model.json": f"{model} model.json".encode(), "tfidf.pkl": f"{model} tfidf.pkl".encode(),
             "meta.json": json.dumps({"version": version, "cutoff": 0.6179, "ie_gate": gate}).encode(),
             "README.txt": f"{version} README.txt".encode(), **(extra or {})}
    manifest = {"version": version, "sha256": {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}}
    return {**files, "manifest.json": json.dumps(manifest).encode()}


def _root(tmp_path: Path) -> Path:
    """A Data-Pipeline folder next to an empty Model-Development/matching/models."""
    (tmp_path / "Data-Pipeline").mkdir()
    (tmp_path / "Model-Development" / "matching" / "models").mkdir(parents=True)
    return tmp_path / "Data-Pipeline"


def _models(tmp_path: Path) -> Path:
    return tmp_path / "Model-Development" / "matching" / "models"


def _put_on_disk(tmp_path: Path, version: str, package: str = "matching-same-device", **kw) -> None:
    folder = _models(tmp_path) / f"{package}-{version}"
    folder.mkdir()
    for name, data in _published(version, **kw).items():
        (folder / name).write_bytes(data)


def test_sync_downloads_the_newest_version(tmp_path):
    root = _root(tmp_path)
    reg = FakeRegistry({"v1.1.0": _published("v1.1.0"), "v1.1.3": _published("v1.1.3")})
    got = H.sync_bundle(session=reg, root=root)
    assert got == {"bundle": "../Model-Development/matching/models/matching-same-device-v1.1.3",
                   "version": "v1.1.3", "new": True, "fallback": None}
    folder = _models(tmp_path) / "matching-same-device-v1.1.3"
    assert sorted(p.name for p in folder.iterdir()) == sorted([*C.BUNDLE_FILES, "manifest.json"])
    assert not list(_models(tmp_path).glob(".*partial"))      # the temporary folder is gone
    assert (root / got["bundle"]).is_dir()                    # the path works from Data-Pipeline/
    assert oct(folder.stat().st_mode & 0o777) == "0o755"      # not mkdtemp's owner-only 0o700


# The registry on 2026-11-28: v1.1.1 and v1.1.2 repeat v1.1.0's files; v1.0.0 has the older gate.
REGISTRY_NOV_28 = {"v1.0.0": _published("v1.0.0", model="m1", gate="e6_e3b"),
                   "v1.1.0": _published("v1.1.0", model="m1"), "v1.1.1": _published("v1.1.1", model="m1"),
                   "v1.1.2": _published("v1.1.2", model="m1")}


def test_a_republished_copy_keeps_the_bundle_in_use(tmp_path):
    # prod's links were made by v1.1.0: taking v1.1.2 would score every MAUDE row again for nothing
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.0", model="m1")
    reg = FakeRegistry(REGISTRY_NOV_28)
    got = H.sync_bundle(session=reg, root=root)
    assert (got["version"], got["new"], got["fallback"]) == ("v1.1.0", False, None)
    # only the small files are read to compare; v1.1.0 is compared from disk
    assert sorted(reg.downloads) == sorted(f"matching-same-device:{v}:{f}" for v in ("v1.0.0", "v1.1.1", "v1.1.2")
                                           for f in ("manifest.json", "meta.json"))


def test_a_machine_without_a_bundle_downloads_the_oldest_identical_version(tmp_path):
    root = _root(tmp_path)
    got = H.sync_bundle(session=FakeRegistry(REGISTRY_NOV_28), root=root)
    assert (got["version"], got["new"]) == ("v1.1.0", True)
    assert [p.name for p in _models(tmp_path).iterdir()] == ["matching-same-device-v1.1.0"]


def test_a_new_model_after_copies_is_taken(tmp_path):
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.0", model="m1")
    reg = FakeRegistry({**REGISTRY_NOV_28, "v1.1.3": _published("v1.1.3", model="m2")})
    assert H.sync_bundle(session=reg, root=root)["version"] == "v1.1.3"


def test_only_a_new_gate_is_also_a_new_model(tmp_path):
    # the same files with gate M1 decide differently (v1.0.0 -> v1.1.0 was such a change)
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.0", model="m1")
    reg = FakeRegistry({**REGISTRY_NOV_28, "v1.1.3": _published("v1.1.3", model="m1", gate="e6_e3b_c1_m1")})
    assert H.sync_bundle(session=reg, root=root)["version"] == "v1.1.3"


def test_the_other_dag_finishing_the_same_download_first_is_fine(tmp_path):
    root = _root(tmp_path)
    reg = FakeRegistry({"v1.1.3": _published("v1.1.3")})
    real_get = reg.get

    def get(url, params=None, timeout=None):
        answer = real_get(url, params, timeout)
        if url.endswith("README.txt:download") and not (_models(tmp_path) / "matching-same-device-v1.1.3").exists():
            _put_on_disk(tmp_path, "v1.1.3")                  # the other run renames its folder now
        return answer

    reg.get = get
    got = H.sync_bundle(session=reg, root=root)
    assert (got["version"], got["new"]) == ("v1.1.3", False)  # the other run sends the e-mail
    assert [p.name for p in _models(tmp_path).iterdir()] == ["matching-same-device-v1.1.3"]


def test_a_models_folder_that_does_not_exist_yet_is_made(tmp_path):
    (tmp_path / "Data-Pipeline").mkdir()                      # a fresh clone: models/ is not in git
    got = H.sync_bundle(session=FakeRegistry({"v1.1.0": _published("v1.1.0")}), root=tmp_path / "Data-Pipeline")
    assert got["new"] is True


def test_sync_uses_a_bundle_already_on_disk_without_downloading(tmp_path):
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.3")
    reg = FakeRegistry({"v1.1.3": _published("v1.1.3")})
    got = H.sync_bundle(session=reg, root=root)
    assert got["version"] == "v1.1.3" and got["new"] is False
    assert reg.downloads == []


def test_sync_reads_every_page_of_versions(tmp_path):
    root = _root(tmp_path)
    reg = FakeRegistry({v: _published(v) for v in ["v1.0.0", "v1.1.0", "v1.1.9", "v1.1.10"]}, pages=2)
    assert H.sync_bundle(session=reg, root=root)["version"] == "v1.1.10"


def test_sync_without_network_uses_the_newest_bundle_on_disk(tmp_path):
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.0")
    _put_on_disk(tmp_path, "v1.1.2")
    _put_on_disk(tmp_path, "v0.0.1", package="matching-same-device-test")   # another package: ignored
    got = H.sync_bundle(session=FakeRegistry({}, down=True), root=root)
    assert got == {"bundle": "../Model-Development/matching/models/matching-same-device-v1.1.2",
                   "version": "v1.1.2", "new": False,
                   "fallback": "ConnectionError: network is unreachable"}


def test_without_network_a_copy_on_disk_keeps_the_bundle_in_use(tmp_path):
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.0", model="m1")
    _put_on_disk(tmp_path, "v1.1.2", model="m1")               # e.g. downloaded by hand
    got = H.sync_bundle(session=FakeRegistry({}, down=True), root=root)
    assert got["version"] == "v1.1.0" and got["fallback"]


def test_a_permission_error_also_falls_back_and_is_named(tmp_path):
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.0")

    class Forbidden(FakeRegistry):
        def get(self, url, params=None, timeout=None):
            return FakeResponse(status=403)

    got = H.sync_bundle(session=Forbidden({}), root=root)
    assert got["version"] == "v1.1.0" and got["fallback"] == "RuntimeError: HTTP 403"


def test_sync_without_network_and_nothing_on_disk_fails(tmp_path):
    root = _root(tmp_path)
    with pytest.raises(RuntimeError, match="could not be used"):
        H.sync_bundle(session=FakeRegistry({}, down=True), root=root)


def test_sync_never_uses_a_damaged_download(tmp_path):
    root = _root(tmp_path)
    reg = FakeRegistry({"v1.1.3": _published("v1.1.3")}, corrupt="tfidf.pkl")
    with pytest.raises(RuntimeError, match="damaged"):
        H.sync_bundle(session=reg, root=root)
    assert list(_models(tmp_path).iterdir()) == []            # no folder, no leftover


def test_sync_never_uses_a_damaged_bundle_on_disk(tmp_path):
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.3")
    (_models(tmp_path) / "matching-same-device-v1.1.3" / "model.json").write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="damaged"):
        H.sync_bundle(session=FakeRegistry({"v1.1.3": _published("v1.1.3")}), root=root)


def test_a_download_that_breaks_halfway_falls_back_and_leaves_nothing(tmp_path):
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.0")
    broken = _published("v1.1.3")
    del broken["tfidf.pkl"]                                   # the registry answers 404 for it
    got = H.sync_bundle(session=FakeRegistry({"v1.1.0": _published("v1.1.0"), "v1.1.3": broken}),
                        root=root)
    assert got["version"] == "v1.1.0" and got["new"] is False and "404" in got["fallback"]
    assert sorted(p.name for p in _models(tmp_path).iterdir()) == ["matching-same-device-v1.1.0"]


def test_a_test_package_is_kept_apart(tmp_path):
    root = _root(tmp_path)
    reg = FakeRegistry({"v0.0.1": _published("v0.0.1")})
    got = H.sync_bundle(package="matching-same-device-test", session=reg, root=root)
    assert got["bundle"].endswith("/matching-same-device-test-v0.0.1")
    assert reg.downloads[0] == "matching-same-device-test:v0.0.1:manifest.json"


# ── the task sync_bundle and its place in the DAGs ───────────────────────────

class FakeTI:
    def __init__(self, xcom):
        self.xcom = xcom

    def xcom_pull(self, task_ids):
        return self.xcom[task_ids]


def test_a_bundle_set_by_hand_wins_and_nothing_is_downloaded(monkeypatch):
    monkeypatch.setattr(H, "sync_bundle", lambda *a, **k: pytest.fail("must not be called"))
    got = H.choose_bundle(params={"bundle": "../Model-Development/matching/models/old", "bundle_package": "x"})
    assert got == {"bundle": "../Model-Development/matching/models/old", "version": None, "new": False}


class FakeTaskInstance:
    dag_id = "vigil_md_matching"


@pytest.mark.parametrize("new, mails", [(True, 1), (False, 0)])
def test_an_empty_bundle_param_uses_the_newest_published_one(monkeypatch, new, mails):
    seen, sent = [], []
    monkeypatch.setattr(H, "_pinned_bundle", lambda: None)
    monkeypatch.setattr(H, "sync_bundle",
                        lambda package: seen.append(package) or {"bundle": "b", "version": "v0.0.1", "new": new,
                                                                 "fallback": None})
    monkeypatch.setattr(H, "send_email", lambda subject, html: sent.append(subject) or True)
    H.choose_bundle(params={"bundle": "", "bundle_package": "matching-same-device-test"},
                    ti=FakeTaskInstance(), run_id="manual__1")
    assert seen == ["matching-same-device-test"]
    assert sent == ["[Vigil-MD] TEST: Matching model matching-same-device-test v0.0.1 now in use"] * mails   # only a new download


def test_a_registry_error_is_e_mailed_not_only_logged(monkeypatch):
    sent = []
    monkeypatch.setattr(H, "_pinned_bundle", lambda: None)
    monkeypatch.setattr(H, "sync_bundle", lambda package: {"bundle": "b", "version": "v1.1.0", "new": False,
                                                           "fallback": "RuntimeError: HTTP 403"})
    monkeypatch.setattr(H, "send_email", lambda subject, html: sent.append((subject, html)) or True)
    got = H.choose_bundle(params={"bundle": "", "bundle_package": ""}, ti=FakeTaskInstance(), run_id="manual__1")
    assert got["bundle"] == "b"                                       # the run goes on with the bundle on disk
    (subject, html), = sent
    assert subject == "[Vigil-MD] Matching model registry not reachable; v1.1.0 on disk used"
    assert "HTTP 403" in html and "Artifact Registry Reader" in html


def test_a_pinned_bundle_is_used_by_every_run_and_the_registry_is_not_asked(monkeypatch, tmp_path):
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.0")
    pin = "../Model-Development/matching/models/matching-same-device-v1.1.0"
    monkeypatch.setattr(H, "REPO", root)
    monkeypatch.setattr(H, "_pinned_bundle", lambda: pin)
    monkeypatch.setattr(H, "sync_bundle", lambda *a, **k: pytest.fail("must not be called"))
    got = H.choose_bundle(params={"bundle": "", "bundle_package": ""}, ti=FakeTaskInstance(), run_id="scheduled__1")
    assert got == {"bundle": pin, "version": "v1.1.0", "new": False}
    # the param still wins for one run
    assert H.choose_bundle(params={"bundle": "other"})["bundle"] == "other"


def test_a_pinned_folder_that_is_missing_or_damaged_fails_the_task(monkeypatch, tmp_path):
    root = _root(tmp_path)
    monkeypatch.setattr(H, "REPO", root)
    monkeypatch.setattr(H, "_pinned_bundle", lambda: "../Model-Development/matching/models/gone")
    with pytest.raises(RuntimeError, match="vigil_md_matching_bundle names .*gone, which is missing or damaged"):
        H.choose_bundle(params={"bundle": "", "bundle_package": ""}, ti=FakeTaskInstance(), run_id="scheduled__1")


def test_the_now_in_use_message_names_the_version_and_the_way_back():
    subject, html = H.build_bundle_message("v1.1.3", "matching-same-device", "vigil_md_matching", "manual__1")
    assert subject == "[Vigil-MD] Matching model matching-same-device v1.1.3 now in use"
    assert "matching-same-device v1.1.3" in html and "manual__1" in html
    assert "re-scores" in html and "drift" in html and "<code>bundle</code>" in html
    assert "<code>vigil_md_matching_bundle</code>" in html


def test_a_test_package_is_marked_as_a_test_in_the_subject():
    # 2026-12-03: "Matching model v0.0.1 now in use" from a dev test read like a prod change
    subject, _ = H.build_bundle_message("v0.0.1", "matching-same-device-test", "vigil_md_matching", "manual__1")
    assert subject == "[Vigil-MD] TEST: Matching model matching-same-device-test v0.0.1 now in use"


def test_tasks_use_the_folder_sync_bundle_chose_unless_one_was_set():
    ti = FakeTI({"sync_bundle": {"bundle": "chosen", "version": "v1.1.3", "new": True}})
    assert H.bundle_folder({"params": {"bundle": ""}, "ti": ti}) == "chosen"
    assert H.bundle_folder({"params": {"bundle": "by-hand"}, "ti": ti}) == "by-hand"


@pytest.mark.parametrize("dag_id, first", [("vigil_md_matching", "candidates"),
                                           ("vigil_md_matching_check", "candidates")])
def test_sync_bundle_runs_first_in_both_dags(dag_id, first):
    from airflow.models import DagBag
    dag = DagBag(dag_folder=str(ROOT / "dags")).get_dag(dag_id)
    t = {x.task_id: x for x in dag.tasks}
    assert t["sync_bundle"].upstream_task_ids == set()
    assert t[first].upstream_task_ids == {"sync_bundle"}
    assert {"alert_on_failure", "mark_run_failed"} <= t["sync_bundle"].downstream_task_ids
    assert dag.params["bundle"] == ""                                # empty = the newest published
    assert dag.params["bundle_package"] == "matching-same-device"


CHAMPION = {"champion_metrics.json": b'{"source": "matching-same-device v1.1.4"}'}


def test_a_bundle_with_champion_metrics_is_downloaded_whole_and_used(tmp_path):
    # T2: s11 adds champion_metrics.json to the bundle and lists it in manifest.json; downloading only
    # the four scorer files made bundle_problems reject the bundle ("champion_metrics.json: missing")
    root = _root(tmp_path)
    reg = FakeRegistry({"v1.1.3": _published("v1.1.3"), "v1.1.4": _published("v1.1.4", extra=CHAMPION)})
    got = H.sync_bundle(session=reg, root=root)
    assert (got["version"], got["new"], got["fallback"]) == ("v1.1.4", True, None)
    folder = _models(tmp_path) / "matching-same-device-v1.1.4"
    assert sorted(p.name for p in folder.iterdir()) == sorted([*C.BUNDLE_FILES, "champion_metrics.json",
                                                               "manifest.json"])
    assert C.bundle_problems(folder, json.loads((folder / "manifest.json").read_text())) == []


def test_a_bundle_with_champion_metrics_on_disk_is_intact(tmp_path):
    root = _root(tmp_path)
    _put_on_disk(tmp_path, "v1.1.4", extra=CHAMPION)
    got = H.sync_bundle(session=FakeRegistry({"v1.1.4": _published("v1.1.4", extra=CHAMPION)}), root=root)
    assert (got["version"], got["new"]) == ("v1.1.4", False)


def test_a_changed_champion_file_rejects_the_download(tmp_path):
    root = _root(tmp_path)
    reg = FakeRegistry({"v1.1.4": _published("v1.1.4", extra=CHAMPION)}, corrupt="champion_metrics.json")
    with pytest.raises(RuntimeError, match="champion_metrics.json: sha256 differs"):
        H.sync_bundle(session=reg, root=root)
    assert not list(_models(tmp_path).iterdir())              # nothing half-downloaded is kept
