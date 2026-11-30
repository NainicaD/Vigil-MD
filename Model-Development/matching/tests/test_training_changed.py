"""ci/training_changed.py: a push publishes the model only when it changed a training input; and
ci/publish.py's skip of a bundle that decides like the newest published one. Offline: git and gcloud
are replaced by fakes."""
import json
import subprocess
from pathlib import Path

import pytest

from ci import publish, training_changed as T

ROOT = Path(__file__).resolve().parents[1]           # Model-Development/matching
M = "Model-Development/matching/"


@pytest.mark.parametrize("path, hit", [
    (M + "scripts/s06_train_models.py", True),
    (M + "scripts/s04_build_feature_table.py", True),
    (M + "vigil_model/same_device_features.py", True),    # the IE gate default changes the bundle
    (M + "labels/label_set_v2.manifest.json", True),
    (M + "sql/labels/05_label_set.sql", True),
    (M + "eval/s08_all.py", True),
    (M + "ci/gate.json", True),
    (M + "requirements-ml.txt", True),
    (".github/workflows/model-training.yml", True),
    (M + "scripts/s12_score_pairs.py", False),            # scoring, not training
    (M + "scripts/s14_udi_agreement.py", False),
    (M + "sql/scoring/01_candidates.sql", False),
    (M + "docs/EXPERIMENTS.md", False),
    (M + "README.md", False),
    (M + "tests/test_gate.py", False),
    (M + "ci/notify.py", False),
    (M + "ci/training_changed.py", False),
    (M + "scripts/s06_train_models.py.bak", False),       # a prefix of a listed file is not that file
    ("Data-Pipeline/dags/vigil_md_matching.py", False),
    (".github/workflows/tests.yml", False),
])
def test_training_inputs(path, hit):
    assert T.training_inputs([path]) == ([path] if hit else [])


def test_every_listed_input_exists():
    # a renamed script would silently stop counting as a training input
    for p in T.TRAINING_INPUTS:
        assert (ROOT / p).exists(), p
    assert (ROOT.parents[1] / T.WORKFLOW).exists()


@pytest.mark.parametrize("paths, changed, words", [
    ([M + "docs/CI_CD.md", M + "scripts/s13_build_candidates.py"], False, "no training input changed (2 other files)"),
    ([M + "docs/x.md", M + "vigil_model/predict.py"], True, "vigil_model/predict.py"),
    (None, True, "not known"),
    ([], False, "no training input changed (0 other files)"),
])
def test_decide(paths, changed, words):
    got, why = T.decide(paths)
    assert got is changed and words in why


class FakeGit:
    def __init__(self, fetch_rc=0, diff_rc=0, out=""):
        self.fetch_rc, self.diff_rc, self.out, self.calls = fetch_rc, diff_rc, out, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        rc = self.fetch_rc if cmd[1] == "fetch" else self.diff_rc
        return subprocess.CompletedProcess(cmd, rc, stdout=self.out, stderr="")


def test_changed_paths_fetches_the_before_commit_then_diffs():
    git = FakeGit(out=f"{M}docs/a.md\n{M}labels/x.json\n")
    assert T.changed_paths("abc", "def", run=git) == [f"{M}docs/a.md", f"{M}labels/x.json"]
    assert git.calls[0] == ["git", "fetch", "--no-tags", "--depth=1", "origin", "abc"]
    assert git.calls[1] == ["git", "diff", "--name-only", "abc", "def"]


@pytest.mark.parametrize("before, git", [
    ("", FakeGit()),                                   # no "before"
    ("0" * 40, FakeGit()),                             # a new branch
    ("abc", FakeGit(fetch_rc=128)),                    # unreachable after a force push
    ("abc", FakeGit(diff_rc=1)),
])
def test_unknown_changes_count_as_changed(before, git):
    assert T.changed_paths(before, "def", run=git) is None
    assert T.decide(None)[0] is True


def test_main_writes_the_step_output(tmp_path, capsys):
    out = tmp_path / "github_output"
    T.main(["--before", "abc", "--after", "def", "--github-output", str(out)],
           run=FakeGit(out=f"{M}README.md\n"))
    assert out.read_text() == "changed=false\n"
    assert "not published" in capsys.readouterr().out
    T.main(["--before", "abc", "--after", "def", "--github-output", str(out)],
           run=FakeGit(out=f"{M}scripts/s06_train_models.py\n"))
    assert out.read_text().splitlines()[-1] == "changed=true"


# ── ci/publish.py: no new version for a bundle that decides like the newest one ──

class FakeGcloud:
    """Answers the gcloud calls publish() makes. published: {version: (manifest, meta)}."""

    def __init__(self, published):
        self.published, self.uploads = published, []

    def __call__(self, cmd, **kw):
        if cmd[:3] == ["gcloud", "artifacts", "versions"] and cmd[3] == "describe":
            ok = cmd[4] in self.published
            return subprocess.CompletedProcess(cmd, 0 if ok else 1, stdout="", stderr="")
        if cmd[:4] == ["gcloud", "artifacts", "versions", "list"]:
            names = "".join(f"projects/p/versions/{v}\n" for v in self.published)
            return subprocess.CompletedProcess(cmd, 0, stdout=names, stderr="")
        if cmd[:4] == ["gcloud", "artifacts", "generic", "download"]:
            version, name = cmd[cmd.index("--version") + 1], cmd[cmd.index("--name") + 1]
            dest = Path(cmd[cmd.index("--destination") + 1])
            manifest, meta = self.published[version]
            (dest / name).write_text(json.dumps(manifest if name == "manifest.json" else meta))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        self.uploads.append(cmd)                       # upload and annotate
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


def _bundle(tmp_path, model_sha, gate):
    b = tmp_path / "bundle"
    b.mkdir()
    (b / "manifest.json").write_text(json.dumps({"sha256": {"model.json": model_sha, "tfidf.pkl": "t"}}))
    (b / "meta.json").write_text(json.dumps({"cutoff": 0.6179, "ie_gate": gate}))
    return b


@pytest.fixture
def passed_gate(tmp_path, monkeypatch):
    gate = tmp_path / "gate.json"
    gate.write_text(json.dumps({"passed": True}))
    monkeypatch.setattr(publish, "gate_problem", lambda g: None)
    monkeypatch.setattr(publish, "dirty_files", lambda root: [])
    return gate


NEWEST = {"v1.1.2": ({"sha256": {"model.json": "m", "tfidf.pkl": "t"}}, {"cutoff": 0.6179, "ie_gate": "e6_e3b_c1"})}


def test_publish_skips_a_bundle_that_decides_like_the_newest(tmp_path, passed_gate, capsys):
    gcloud = FakeGcloud(dict(NEWEST))
    rc = publish.publish(_bundle(tmp_path, "m", "e6_e3b_c1"), "v1.1.3", "matching-same-device", {},
                         gate_json=passed_gate, root=tmp_path, print_only=False, run=gcloud)
    assert rc == 0 and gcloud.uploads == []
    assert "not published: same model, encoder, cutoff and IE gate as matching-same-device v1.1.2" in capsys.readouterr().out


@pytest.mark.parametrize("model_sha, gate", [("other", "e6_e3b_c1"), ("m", "e6_e3b_c1_m1")])
def test_publish_uploads_a_new_model_or_a_new_gate(tmp_path, passed_gate, model_sha, gate):
    gcloud = FakeGcloud(dict(NEWEST))
    rc = publish.publish(_bundle(tmp_path, model_sha, gate), "v1.1.3", "matching-same-device", {"git": "g"},
                         gate_json=passed_gate, root=tmp_path, print_only=False, run=gcloud)
    assert rc == 0 and [c[3] for c in gcloud.uploads] == ["upload", "update"]
