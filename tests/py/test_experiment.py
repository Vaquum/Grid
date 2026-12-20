"""The Experiment view's server side (grid/experiment.py): a manifest's
values edited as text, what ``limen validate`` says, and a Limen project's
experiments and runs, with a stand-in ``limen`` command
(tests/fixtures/fake_limen.py) that writes rounds and stops as Limen does;
and the routes that write, refused without the page's token."""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from typing import Any
from unittest import mock

from grid.__main__ import Wiring
from grid.experiment import (
    Project,
    get_value,
    remove_value,
    set_values,
    validation_errors,
)
from grid.limen import read_experiment
from grid.recording import GROUPS, manifest_values, policy
from grid.server import direct_host, serve
from grid.sweep import Json, Sweep

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE = os.path.join(HERE, "..", "fixtures", "fake_limen.py")
MANIFEST = os.path.join(HERE, "..", "fixtures", "limen_run",
                        "lightgbm_binary_full.yaml")


def manifest_text() -> str:
    with open(MANIFEST, encoding="utf-8") as f:
        return f.read()


def wait(check: Any, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        time.sleep(0.05)


class ManifestText(unittest.TestCase):
    def test_plain_values_read_at_their_dotted_paths(self) -> None:
        text = manifest_text()
        self.assertEqual(get_value(text, "metadata.mode"), "development")
        self.assertEqual(get_value(text, "metadata.limen_version"), "5.14.0")
        self.assertEqual(get_value(text, "uel.search_strategy.seed"),
                         "20261009")
        self.assertEqual(get_value(text, "uel.n_permutations"), "500")
        self.assertIsNone(get_value(text, "uel.output_path"))
        self.assertIsNone(get_value(text, "nothing.here"))

    def test_values_set_in_place_and_nothing_else_changes(self) -> None:
        text = manifest_text()
        out = set_values(text, {"uel.n_permutations": 2500,
                                "uel.search_strategy.seed": 7,
                                "uel.record_execution": True,
                                "uel.output_path": "exp/1/s1"})
        self.assertEqual(get_value(out, "uel.n_permutations"), "2500")
        self.assertEqual(get_value(out, "uel.search_strategy.seed"), "7")
        self.assertEqual(get_value(out, "uel.record_execution"), "true")
        self.assertEqual(get_value(out, "uel.output_path"), "exp/1/s1")
        changed = [d for d in difflib.ndiff(text.splitlines(),
                                            out.splitlines())
                   if d[:2] in ("- ", "+ ")]
        self.assertEqual(changed, [
            "-   n_permutations: 500", "+   n_permutations: 2500",
            "-     seed: 20261009", "+     seed: 7",
            "+   record_execution: true", '+   output_path: "exp/1/s1"'])
        self.assertTrue(out.endswith("\n"))
        self.assertEqual(remove_value(out, "uel.output_path").count(
            "output_path"), 0)

    def test_comments_stay_and_a_missing_mapping_is_added(self) -> None:
        text = ("metadata:\n  name: a  # its name\n"
                "uel:\n  n_permutations: 5 # five\n")
        out = set_values(text, {"uel.n_permutations": 9,
                                "uel.search_strategy.seed": 3,
                                "metadata.name": "b"})
        self.assertIn("  n_permutations: 9  # five\n", out)
        self.assertIn("  name: \"b\"  # its name\n", out)
        self.assertIn("uel:\n  n_permutations: 9  # five\n  search_strategy:\n"
                      "    seed: 3\n", out)

    def test_a_mapping_written_inline_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "uel is written inline"):
            set_values("uel: {n_permutations: 5}\n",
                       {"uel.n_permutations": 6})
        self.assertIsNone(get_value("uel: {n_permutations: 5}\n",
                                    "uel.n_permutations"))
        with self.assertRaisesRegex(ValueError, "holds a mapping"):
            set_values(manifest_text(), {"uel.search_strategy": 1})


class Validation(unittest.TestCase):
    def test_limens_problems_with_their_paths_and_lines(self) -> None:
        # as limen validate (5.20.0) prints them
        errors = validation_errors(
            "Validating bad.yaml ...\n"
            "  ERROR  [uel.n_permutations]: 'n_permutations' must be a int\n"
            "  ✗ 1 error(s) found\n")
        self.assertEqual(errors, [{"line": None, "path": "uel.n_permutations",
                                   "message": "'n_permutations' must be a "
                                              "int"}])
        parse = validation_errors(
            "Validating parse.yaml ...\n"
            "  PARSE ERROR (line 5): while parsing a flow sequence\n"
            '  in "<unicode string>", line 4, column 8:\n'
            "      bad: [1, 2\n"
            "           ^ (line: 4)\n"
            "expected ',' or ']', but got ':'\n"
            "  ✗ 1 error(s) found\n")
        self.assertEqual(len(parse), 1)
        self.assertEqual((parse[0]["line"], parse[0]["path"]), (5, ""))
        self.assertTrue(parse[0]["message"].startswith(
            "while parsing a flow sequence\n"))
        self.assertIn("but got ':'", parse[0]["message"])


class ProjectRuns(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="grid-project-")
        self.root = os.path.join(self.tmp, "lab")
        os.makedirs(os.path.join(self.root, "manifests"))
        with open(os.path.join(self.root, "limen.toml"), "w") as f:
            f.write("[store]\n")
        self.pace = os.environ.get("FAKE_LIMEN_PACE")
        os.environ["FAKE_LIMEN_PACE"] = "0.03"
        self.p = Project(self.root, FAKE)
        self.opened: list[str] = []
        self.read: list[list[str]] = []
        self.planned: list[int | None] = []
        self.p.opener = self.opener

    def opener(self, key: str, dirs: list[str],
               planned: int | None = None) -> str:
        self.opened.append(key)
        self.read.append([os.path.basename(d) for d in dirs])
        self.planned.append(planned)
        return "p%d" % len(self.opened)

    def tearDown(self) -> None:
        self.p.discovery_stop.set()
        for proc in self.p.procs.values():
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        os.environ.pop("FAKE_LIMEN_FAIL", None)
        if self.pace is None:
            os.environ.pop("FAKE_LIMEN_PACE", None)
        else:
            os.environ["FAKE_LIMEN_PACE"] = self.pace
        shutil.rmtree(self.tmp)

    def run_of(self, rid: str) -> Json:
        return next(r for r in self.p.runs() if r["id"] == rid)

    def test_a_project_needs_its_limen_toml(self) -> None:
        with self.assertRaisesRegex(ValueError, "no limen.toml"):
            Project(self.tmp, FAKE)

    def test_shared_project_runs_discover_live_and_after_restart(self) -> None:
        human = Project(self.root, FAKE)
        seen: list[str] = []
        human.opener = lambda key, dirs, planned: seen.append(key) or key
        human.follow()
        try:
            self.p.create("shared", template="lightgbm_binary")
            rid = self.p.start("shared", 80, 1, True, True)
            wait(lambda: rid in seen)
            self.assertEqual(self.run_of(rid)["state"], "running")
            self.p.stop(rid)
            wait(lambda: self.run_of(rid)["state"] == "stopped")
            second = self.p.start("shared", 3, 1, True, True)
            wait(lambda: self.run_of(second)["state"] == "finished")
            self.assertIn(second, {r["projectRun"] for r in human.catalog()})
        finally:
            human.discovery_stop.set()
        restarted = Project(self.root, FAKE)
        reopened: list[str] = []
        restarted.opener = lambda key, dirs, planned: (
            reopened.append(key) or key)
        restarted.follow()
        try:
            self.assertEqual({r["projectRun"] for r in restarted.catalog()},
                             {rid, second})
            self.assertEqual(reopened, [])
            restarted.open(second)
            self.assertEqual(reopened, [second])
        finally:
            restarted.discovery_stop.set()

    def test_limens_version_templates_and_validation(self) -> None:
        self.assertEqual(self.p.version, "5.20.0")
        self.assertEqual([t["name"] for t in self.p.templates],
                         ["lightgbm_binary", "logreg_binary"])
        self.assertEqual(self.p.validate(manifest_text()), [])
        bad = self.p.validate(manifest_text().replace(
            "prep_each_round", "BAD_VALUE: 1\n  prep_each_round"))
        self.assertEqual(bad[0]["path"], "uel.n_permutations")
        parse = self.p.validate("a: 1\nb: PARSE_ME\n")
        self.assertEqual(parse[0]["line"], 2)

    def test_new_run_defaults_to_explicit_sweep_policy(self) -> None:
        self.p.version = "5.30.2"
        self.p.create("sweep", template="lightgbm_binary")
        original = self.p.manifest("sweep")["text"]
        rid = self.p.start("sweep", 2, 1)
        folder = os.path.join(self.root, rid)
        with open(os.path.join(folder, "grid-run.json")) as stream:
            record = json.load(stream)
        self.assertEqual(record["recordingMode"], "sweep")
        self.assertEqual(record["recordingPolicy"], policy("sweep"))
        self.assertEqual(record["sourceIdentity"]["sha256"],
                         hashlib.sha256(original.encode()).hexdigest())
        self.assertEqual(record["runtimeIdentity"]["limenVersion"], "5.30.2")
        with open(os.path.join(folder, "manifests", "s1.yaml")) as stream:
            launched = stream.read()
        self.assertIn("# grid-recording-mode: sweep\n", launched)
        for key in manifest_values("sweep"):
            self.assertEqual(get_value(launched, key), "false")
        self.assertEqual(self.run_of(rid)["recordingMode"], "sweep")
        self.assertEqual(next(r for r in self.p.catalog()
                              if r["projectRun"] == rid)["recordingMode"],
                         "sweep")
        self.assertEqual(self.p.manifest("sweep")["text"], original)
        wait(lambda: self.run_of(rid)["state"] == "finished")
        with self.assertRaisesRegex(ValueError, "Sweep cannot resume"):
            self.p.resume(rid)

    def test_inspect_enables_evidence_and_retains_source_seeds(self) -> None:
        self.p.version = "5.30.2"
        self.p.create("inspect", text=set_values(manifest_text(),
                                                  manifest_values("sweep")))
        provenance = {"sourceSeeds": [98, 3], "source": {"run": "p1"}}
        rid = self.p.start("inspect", 4, 2, recording_mode="inspect",
                           provenance=provenance)
        provenance["source"]["run"] = "changed"
        folder = os.path.join(self.root, rid)
        for label, seed in (("s1", "98"), ("s2", "3")):
            with open(os.path.join(folder, "manifests", label + ".yaml")) \
                    as stream:
                launched = stream.read()
            for key in manifest_values("inspect"):
                self.assertEqual(get_value(launched, key), "true")
            self.assertEqual(get_value(launched, "uel.search_strategy.seed"),
                             seed)
            for key in ("sfd.params.fee_bps", "sfd.params.slip_bps",
                        "sfd.manifest.split_dates.train_start",
                        "sfd.manifest.data_source.method"):
                self.assertEqual(get_value(launched, key),
                                 get_value(manifest_text(), key))
        run = self.run_of(rid)
        self.assertEqual(run["recordingPolicy"], policy("inspect"))
        self.assertEqual(run["provenance"]["source"]["run"], "p1")
        self.assertEqual([s["seed"] for s in run["shards"]], [98, 3])
        wait(lambda: self.run_of(rid)["state"] == "finished")

    def test_named_modes_fail_closed_before_run_creation(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        for version in ("5.20.0", "5.30.0", "5.30.1"):
            self.p.version = version
            for mode in ("sweep", "inspect"):
                with self.assertRaisesRegex(ValueError, "Limen >= 5.30.2"):
                    self.p.start("exp", 2, 1, recording_mode=mode)
        self.p.version = "5.30.2"
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.p.start("exp", 2, 1, True, True, recording_mode="sweep")
        with self.assertRaisesRegex(ValueError, "mode must be"):
            self.p.start("exp", 2, 1, recording_mode="unknown")
        with self.assertRaisesRegex(ValueError, "sourceSeeds"):
            self.p.start("exp", 2, 1, recording_mode="inspect",
                         provenance={"sourceSeeds": [1, 2]})
        self.assertEqual(self.p.runs(), [])

    def test_legacy_launch_writes_every_recording_group(self) -> None:
        self.p.version = "6.0.1"
        text = set_values(manifest_text(),
                          {"uel.recording.predictions": False})
        self.p.create("legacy", text=text)
        rid = self.p.start("legacy", 2, 1, True, True)
        with open(os.path.join(self.root, rid, "manifests", "s1.yaml")) \
                as stream:
            launched = stream.read()
        self.assertEqual(get_value(launched, "uel.recording.predictions"),
                         "false")
        for key in ("alignment", "trade_ledger", "fold_details"):
            self.assertEqual(get_value(launched, "uel.recording." + key),
                             "true")
        run = self.run_of(rid)
        self.assertEqual(run["recordingPolicy"]["recording"], {
            "predictions": False, "alignment": True, "trade_ledger": True,
            "fold_details": True})
        wait(lambda: self.run_of(rid)["state"] == "finished")
        self.p.version = "5.20.0"
        self.p.create("old", text=manifest_text())
        rid = self.p.start("old", 2, 1, True, True)
        with open(os.path.join(self.root, rid, "manifests", "s1.yaml")) \
                as stream:
            launched = stream.read()
        for key in GROUPS:
            self.assertIsNone(get_value(launched, "uel.recording." + key))
        wait(lambda: self.run_of(rid)["state"] == "finished")

    def test_legacy_inline_recording_policy_is_never_guessed(self) -> None:
        text = manifest_text().replace("uel:\n", "uel:\n  recording: "
                                       "{predictions: false}\n")
        self.p.create("legacy", text=text)
        with self.assertRaisesRegex(ValueError,
                                    "uel.recording is written inline"):
            self.p.start("legacy", 2, 1, False, False)
        self.assertEqual(self.p.runs(), [])

    def test_historical_run_reads_native_partial_policy(self) -> None:
        self.p.create("legacy", template="lightgbm_binary")
        rid = self.p.start("legacy", 2, 1, False, False)
        wait(lambda: self.run_of(rid)["state"] == "finished")
        folder = os.path.join(self.root, rid)
        record_path = os.path.join(folder, "grid-run.json")
        with open(record_path) as stream:
            record = json.load(stream)
        record.pop("recordingPolicy")
        record.pop("recordingMode")
        with open(record_path, "w") as stream:
            json.dump(record, stream)
        copy_path = os.path.join(folder, "manifests", "s1.yaml")
        with open(copy_path) as stream:
            text = stream.read().replace("uel:\n", "uel:\n  recording: "
                                         "{predictions: false}\n")
        with open(copy_path, "w") as stream:
            stream.write(text)
        metadata_path = os.path.join(folder, "s1", "metadata.json")
        with open(metadata_path) as stream:
            metadata = json.load(stream)
        metadata["recording"] = {"predictions": False}
        with open(metadata_path, "w") as stream:
            json.dump(metadata, stream)
        historical = self.run_of(rid)
        self.assertEqual(historical["recordingMode"], "legacy")
        self.assertFalse(historical["recordingPolicy"]["recording"][
            "predictions"])
        self.assertTrue(historical["recordingPolicy"]["recording"]["alignment"])
        os.unlink(metadata_path)
        unknown = self.run_of(rid)
        self.assertIsNone(unknown["recordingPolicy"]["recording"]["predictions"])
        self.assertIn("unknown", unknown["recordingReason"])

    def test_named_runs_persist_generated_single_shard_seed(self) -> None:
        self.p.version = "5.30.2"
        text = remove_value(manifest_text(), "uel.search_strategy.seed")
        self.p.create("exp", text=text)
        with mock.patch("grid.experiment.random.randrange", return_value=743):
            rid = self.p.start("exp", 2, 1)
        self.assertEqual(self.run_of(rid)["shards"][0]["seed"], 743)
        with open(os.path.join(self.root, rid, "manifests", "s1.yaml")) \
                as stream:
            self.assertEqual(get_value(stream.read(),
                                       "uel.search_strategy.seed"), "743")
        wait(lambda: self.run_of(rid)["state"] == "finished")

    def test_creation_version_refuses_a_concurrent_edit_before_start(self):
        created = self.p.create_versioned("race", text=manifest_text())
        original = self.p.manifest("race")
        self.assertEqual(created["version"], original["version"])
        self.p.save("race", original["text"] + "# concurrent edit\n",
                    original["version"])
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            self.p.start("race", 2, 1, False, False, created["version"])
        self.assertEqual(self.p.runs(), [])

    def test_each_launch_replaces_inherited_inspect_provenance(self):
        self.p.version = "5.30.2"
        text = '# grid-inspect-provenance: {"requestId":"previous"}\n' \
            + manifest_text()
        self.p.create("inherited", text=text)
        for mode, provenance in (("sweep", None), ("inspect", None),
                                 ("inspect", {"requestId": "current"})):
            with self.subTest(mode=mode, provenance=provenance):
                rid = self.p.start("inherited", 2, 1, recording_mode=mode,
                                   provenance=provenance)
                wait(lambda rid=rid: self.run_of(rid)["state"] == "finished")
                folder = os.path.join(self.root, rid, "s1")
                with open(os.path.join(folder, "metadata.json")) as stream:
                    metadata = stream.read()
                with open(os.path.join(folder, "s1.yaml")) as stream:
                    launched = stream.read()
                experiment = read_experiment(metadata, "metadata.json",
                                             "s1.yaml", launched)
                self.assertEqual(experiment["provenance"], provenance)
                self.assertEqual(self.run_of(rid)["provenance"], provenance)

    def test_failed_process_start_still_has_a_durable_inspect_admission(self):
        self.p.version = "5.30.2"
        self.p.create("partial", text=manifest_text())
        provenance = {"requestId": "native", "requestFingerprint": "exact"}
        with mock.patch.object(self.p, "_spawn",
                               side_effect=OSError("process unavailable")), \
                self.assertRaisesRegex(ValueError, "could not be started"):
            self.p.start("partial", 2, 1, recording_mode="inspect",
                         provenance=provenance)
        admission = self.p.inspect_admission("native", "exact")
        self.assertIsNotNone(admission)
        assert admission is not None
        self.assertEqual(self.run_of(admission["run"])["state"], "failed")
        with self.assertRaisesRegex(ValueError, "identity is uncertain"):
            self.p.inspect_admission("native", "another-intent")

    def test_unreadable_history_cannot_prove_no_inspect_admission(self):
        os.makedirs(os.path.join(self.root, "results", "dev"))
        with mock.patch("grid.experiment.os.listdir",
                        side_effect=PermissionError("history unreadable")), \
                self.assertRaisesRegex(PermissionError, "history unreadable"):
            self.p.inspect_admission("native", "exact")

    def test_an_experiment_from_a_template_or_a_manifest(self) -> None:
        self.p.create("first", template="lightgbm_binary")
        self.assertEqual(get_value(self.p.manifest("first")["text"],
                                   "metadata.name"), "first")
        text = set_values(manifest_text(), {"uel.output_path": "x/1/s1"})
        self.p.create("second", text=text)
        made = self.p.manifest("second")["text"]
        self.assertEqual(get_value(made, "metadata.name"), "second")
        self.assertIsNone(get_value(made, "uel.output_path"))
        with self.assertRaisesRegex(ValueError, "exists already"):
            self.p.create("first", template="lightgbm_binary")
        with self.assertRaisesRegex(ValueError, "letters, digits"):
            self.p.create("../up", text=text)
        with self.assertRaisesRegex(ValueError, "no template"):
            self.p.create("third", template="nothing")
        names = [e["name"] for e in self.p.experiments(self.p.runs())]
        self.assertEqual(names, ["first", "second"])

    def test_a_manifest_written_as_yml_is_that_file(self) -> None:
        path = os.path.join(self.root, "manifests", "short.yml")
        with open(path, "w") as f:
            f.write(manifest_text())
        exps = self.p.experiments(self.p.runs())
        self.assertEqual([(e["name"], e["file"]) for e in exps],
                         [("short", "manifests/short.yml")])
        m = self.p.manifest("short")
        self.p.save("short", m["text"] + "# more\n", m["version"])
        self.assertEqual(sorted(os.listdir(os.path.dirname(path))),
                         ["short.yml"])
        with open(path) as f:
            self.assertTrue(f.read().endswith("# more\n"))
        with self.assertRaisesRegex(ValueError, "short.yml exists already"):
            self.p.create("short", template="lightgbm_binary")
        self.assertEqual(self.p.diff("short", m["text"])["against"], None)
        rid = self.p.start("short", 3, 1, False, False)
        wait(lambda: self.run_of(rid)["state"] == "finished")
        self.assertIn("+++ manifests/short.yml",
                      self.p.diff("short", "x\n")["diff"])
        # beside a .yaml of the same name, the .yaml is the experiment
        with open(os.path.join(self.root, "manifests", "short.yaml"),
                  "w") as f:
            f.write(manifest_text())
        exps = self.p.experiments(self.p.runs())
        self.assertEqual([(e["name"], e["file"]) for e in exps],
                         [("short", "manifests/short.yaml")])

    def test_a_manifest_changed_on_disk_is_not_overwritten(self) -> None:
        self.p.create("first", template="lightgbm_binary")
        m = self.p.manifest("first")
        version = self.p.save("first", m["text"] + "# one\n", m["version"])
        self.assertEqual(self.p.manifest("first")["version"], version)
        exp = self.p.experiments(self.p.runs())[0]
        self.assertEqual(exp["version"], version)
        # written elsewhere, even at once and at the same size: refused
        path = os.path.join(self.root, "manifests", "first.yaml")
        with open(path, "w") as f:
            f.write(m["text"] + "# two\n")
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            self.p.save("first", m["text"] + "# three\n", version)
        with self.assertRaisesRegex(ValueError, "names the version"):
            self.p.save("first", m["text"], None)
        with open(path) as f:
            self.assertTrue(f.read().endswith("# two\n"))

    def test_a_run_runs_the_manifest_shown(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        shown = self.p.manifest("exp")["version"]
        # changed on disk after the page read it: not what the page shows
        with open(os.path.join(self.root, "manifests", "exp.yaml"),
                  "a") as f:
            f.write("# changed elsewhere\n")
        with self.assertRaisesRegex(ValueError, "changed on disk since it "
                                                "was opened"):
            self.p.start("exp", 2, 1, False, False, shown)
        self.assertEqual(self.p.runs(), [])
        rid = self.p.start("exp", 2, 1, False, False,
                           self.p.manifest("exp")["version"])
        wait(lambda: self.run_of(rid)["state"] == "finished")

    def test_one_name_is_made_once(self) -> None:
        text = manifest_text()
        results: list[str] = []

        def make() -> None:
            try:
                results.append(self.p.create("same", text=text))
            except ValueError as err:
                results.append(str(err))
        threads = [threading.Thread(target=make) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(sorted(results), ["manifests/same.yaml exists "
                                           "already"] * 3 + ["same"])

    def test_limens_failures_are_said(self) -> None:
        os.environ["FAKE_LIMEN_FAIL"] = "list-templates"
        with self.assertRaisesRegex(ValueError, "list-templates failed: "
                                                "Error: no templates here"):
            Project(self.root, FAKE)

    def test_a_run_in_shards_stops_and_resumes(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        # slow enough to stop half way
        os.environ["FAKE_LIMEN_PACE"] = "0.2"
        rid = self.p.start("exp", 39, 2, True, True)
        folder = os.path.join(self.root, rid)
        self.assertTrue(rid.startswith("results/dev/exp/"))
        with open(os.path.join(folder, "grid-run.json")) as f:
            record = json.load(f)
        # two shards of 20 rounds (39 rounded up), their seeds apart
        self.assertEqual([(s["label"], s["rounds"], s["seed"])
                          for s in record["shards"]],
                         [("s1", 20, 20261009), ("s2", 20, 20261010)])
        self.assertEqual(record["threads"], max(1, self.p.cores // 2))
        with open(os.path.join(folder, "manifests", "s2.yaml")) as f:
            copy = f.read()
        self.assertEqual(get_value(copy, "uel.output_path"),
                         rid.removeprefix("results/dev/") + "/s2")
        self.assertEqual(get_value(copy, "uel.record_model_outputs"), "true")
        # it opens in the sweep once each shard has written a round
        wait(lambda: self.opened == [rid])
        wait(lambda: all(s["rows"] >= 3 for s in self.run_of(rid)["shards"]))
        self.p.stop(rid)
        wait(lambda: self.run_of(rid)["state"] == "stopped")
        stopped = self.run_of(rid)
        self.assertLess(stopped["rows"], 40)
        for label in ("s1", "s2"):
            self.assertTrue(os.path.isfile(os.path.join(
                folder, label, "checkpoint.json")))
        self.assertEqual([s["checkpoint"] for s in stopped["shards"]],
                         [True, True])
        with self.assertRaisesRegex(ValueError, "no shard .* is running"):
            self.p.stop(rid)
        self.p.resume(rid)
        wait(lambda: self.run_of(rid)["state"] == "finished")
        done = self.run_of(rid)
        self.assertEqual((done["rows"], done["planned"]), (40, 40))
        self.assertEqual(done["open"], "p1")
        self.assertEqual(self.p.open(rid), "p1")
        with open(os.path.join(folder, "logs", "s1.log")) as f:
            self.assertIn("Resuming", f.read())

    def test_starts_side_by_side_take_their_own_folders(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        got: list[str] = []
        threads = [threading.Thread(target=lambda: got.append(
            self.p.start("exp", 2, 1, False, False))) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(len(set(got)), 3)
        for rid in got:
            wait(lambda rid=rid: self.run_of(rid)["state"] == "finished")

    def test_a_shard_that_cannot_start_is_recorded(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        os.environ["FAKE_LIMEN_PACE"] = "0.2"
        spawn = self.p._spawn
        calls: list[int] = []

        def second_fails(args: list[str], log: str,
                         threads: int) -> subprocess.Popen[bytes]:
            calls.append(1)
            if len(calls) == 2:
                raise OSError("too many open files")
            return spawn(args, log, threads)
        with mock.patch.object(self.p, "_spawn", new=second_fails), \
                self.assertRaisesRegex(ValueError, "could not be started "
                                       "for s2 and s3: too many open"):
            self.p.start("exp", 30, 3, False, False)
        rid = self.p.runs()[0]["id"]
        run = self.run_of(rid)
        self.assertEqual([s["state"] for s in run["shards"]],
                         ["running", "failed", "failed"])
        self.assertEqual(run["shards"][1]["tail"], "limen run could not be "
                         "started: too many open files")
        # the shard that started is the run's, and stops
        self.p.stop(rid)
        wait(lambda: self.run_of(rid)["shards"][0]["state"] == "stopped")

    def test_a_process_that_is_no_longer_the_shard_is_left_alone(
            self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        rid = self.p.start("exp", 2, 1, False, False)
        wait(lambda: self.run_of(rid)["state"] == "finished")
        # a record of a previous server's, whose shard's process id now
        # belongs to another process
        other = subprocess.Popen(["sleep", "30"])
        try:
            path = os.path.join(self.root, rid, "grid-run.json")
            with open(path) as f:
                record = json.load(f)
            record["shards"][0].update(state="running", pid=other.pid)
            with open(path, "w") as f:
                json.dump(record, f)
            self.p.procs.clear()
            with self.assertRaisesRegex(ValueError, "no shard .* is running"):
                self.p.stop(rid)
            self.assertIsNone(other.poll())
        finally:
            other.send_signal(signal.SIGKILL)
            other.wait()

    def test_rounds_are_records_not_lines(self) -> None:
        path = os.path.join(self.tmp, "results.csv")
        with open(path, "w") as f:
            f.write('a,b\n1,"two\nlines"\n3,"a ""quoted""\nfield"\n')
        self.assertEqual(self.p._rows(path), 2)
        # read on from where it stopped, a record split across the writes
        with open(path, "a") as f:
            f.write('5,"half')
        self.assertEqual(self.p._rows(path), 2)
        with open(path, "a") as f:
            f.write(' and\nhalf"\n6,x\n')
        self.assertEqual(self.p._rows(path), 4)
        # written again from the start: counted again, shorter or not
        with open(path, "w") as f:
            f.write("a,b\n1,2\n")
        self.assertEqual(self.p._rows(path), 1)
        with open(path, "w") as f:
            f.write("a,b\n7,8\n9,10\n11,12\n")
        self.assertEqual(self.p._rows(path), 3)
        with open(path, "w") as f:
            f.write('a,b\n"x\ny",1\n13,14\n15,16\n17,18\n')
        self.assertEqual(self.p._rows(path), 4)

    def test_a_run_removed_while_listed_is_passed_over(self) -> None:
        gone = os.path.join(self.root, "results", "dev", "gone")
        folders = self.p._run_folders()
        with mock.patch.object(self.p, "_run_folders",
                               new=lambda: [(gone, "limen"), *folders]):
            self.assertEqual(self.p.runs(), [])

    def test_a_shard_stopped_from_outside_grid_resumes(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        os.environ["FAKE_LIMEN_PACE"] = "0.2"
        rid = self.p.start("exp", 20, 1, False, False)
        wait(lambda: self.run_of(rid)["rows"] >= 2)
        # a SIGTERM that is not Grid's: Limen stops cleanly (exit 0) with
        # a checkpoint, its rounds not all written
        pid = self.p.procs[(rid, "s1")].pid
        os.kill(pid, signal.SIGTERM)
        wait(lambda: self.run_of(rid)["state"] != "running")
        run = self.run_of(rid)
        self.assertEqual((run["state"], run["shards"][0]["exit"]),
                         ("stopped", 0))
        self.assertLess(run["rows"], 20)
        os.environ["FAKE_LIMEN_PACE"] = "0.01"
        self.p.resume(rid)
        wait(lambda: self.run_of(rid)["state"] == "finished")
        self.assertEqual(self.run_of(rid)["rows"], 20)

    def test_a_run_is_opened_once_when_asked_at_once(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        rid = self.p.start("exp", 4, 1, False, False)
        wait(lambda: self.run_of(rid)["state"] == "finished")
        wait(lambda: self.opened == [rid])
        self.p.opened.clear()
        self.opened.clear()
        entered = threading.Event()
        release = threading.Event()

        def slow(key: str, dirs: list[str],
                 planned: int | None = None) -> str:
            entered.set()
            release.wait(5)
            return self.opener(key, dirs, planned)
        self.p.opener = slow
        got: list[str] = []
        first = threading.Thread(target=lambda: got.append(self.p.open(rid)))
        first.start()
        entered.wait(5)
        second = threading.Thread(target=lambda: got.append(self.p.open(rid)))
        second.start()
        time.sleep(0.2)
        release.set()
        first.join(5)
        second.join(5)
        self.assertEqual((got, self.opened), (["p1", "p1"], [rid]))

    def test_a_shard_that_wrote_no_round_is_left_out_and_said(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        # s2 fails before its first round; s1 runs on
        os.environ["FAKE_LIMEN_FAIL"] = "s2"
        rid = self.p.start("exp", 10, 2, False, False)
        wait(lambda: self.opened == [rid])
        self.assertEqual(self.read, [["s1"]])
        # read without s2, the run still plans its 10 rows: not done when
        # s1 has written its 5
        self.assertEqual(self.planned, [10])
        wait(lambda: self.run_of(rid)["state"] == "failed")
        run = self.run_of(rid)
        self.assertEqual(run["note"], "s2 ended without writing a round, so "
                                      "the run is read without it")
        s1, s2 = run["shards"]
        self.assertEqual((s1["state"], s1["rows"], s1["tail"]),
                         ("finished", 5, None))
        self.assertEqual((s2["state"], s2["exit"], s2["checkpoint"]),
                         ("failed", 1, False))
        self.assertTrue(s2["tail"].endswith("RuntimeError: no data"))

    def test_a_run_that_wrote_no_round_says_so(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        os.environ["FAKE_LIMEN_FAIL"] = "s1"
        rid = self.p.start("exp", 4, 1, False, False)
        wait(lambda: self.run_of(rid)["note"] is not None)
        run = self.run_of(rid)
        self.assertEqual((run["state"], run["open"]), ("failed", None))
        self.assertEqual(run["note"], "%s ended without writing a round; its "
                                      "logs/ say why" % rid)
        self.assertEqual(self.opened, [])
        with self.assertRaisesRegex(ValueError, "without writing a round"):
            self.p.open(rid)

    def test_what_is_not_run(self) -> None:
        text = manifest_text()
        self.p.create("grid", text=text.replace("type: random",
                                                "type: grid"))
        with self.assertRaisesRegex(ValueError, "random search"):
            self.p.start("grid", 10, 2, True, True)
        self.p.create("bad", text=text.replace(
            "prep_each_round", "BAD_VALUE: 1\n  prep_each_round"))
        with self.assertRaisesRegex(ValueError, "manifest preflight"):
            self.p.start("bad", 10, 1, True, True)
        for rounds, shards in ((0, 1), (10, 0), (3, 4), (True, 1)):
            with self.assertRaises(ValueError):
                self.p.start("grid", rounds, shards, True, True)
        with self.assertRaisesRegex(ValueError, "no run"):
            self.p.stop("results/dev/../../etc")

    def test_the_manifest_against_its_last_run(self) -> None:
        self.p.create("exp", template="lightgbm_binary")
        self.assertEqual(self.p.diff("exp", "x")["against"], None)
        rid = self.p.start("exp", 4, 1, False, False)
        wait(lambda: self.run_of(rid)["state"] == "finished")
        text = self.p.manifest("exp")["text"]
        d = self.p.diff("exp", text.replace("n_permutations: 500",
                                            "n_permutations: 800"))
        self.assertEqual(d["against"], rid)
        self.assertIn("-  n_permutations: 500\n+  n_permutations: 800",
                      d["diff"])

    def test_a_run_made_outside_grid_is_listed(self) -> None:
        d = os.path.join(self.root, "results", "dev", "other_20260101_000000")
        os.makedirs(d)
        fixture = os.path.dirname(MANIFEST)
        for name in ("metadata.json", "results.csv",
                     "lightgbm_binary_full.yaml"):
            shutil.copy(os.path.join(fixture, name), d)
        run = self.p.runs()[0]
        self.assertEqual((run["kind"], run["experiment"], run["rows"],
                          run["planned"], run["state"]),
                         ("limen", "lightgbm_binary_full", 40, 500,
                          "incomplete"))
        with self.assertRaisesRegex(ValueError, "not a run Grid started"):
            self.p.stop(run["id"])


class Routes(unittest.TestCase):
    """The project's routes: what writes is refused without the page's
    token, from another origin, or not as JSON."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="grid-routes-")
        with open(os.path.join(self.tmp, "limen.toml"), "w") as f:
            f.write("[store]\n")
        self.httpd = serve(Sweep("s"), lambda: b"page", "127.0.0.1", 0,
                           Project(self.tmp, FAKE), "t0ken")
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        host, port = self.httpd.server_address[:2]
        self.base = "http://%s:%d" % (host, port)

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.tmp)

    def post(self, path: str, body: Any, **headers: str) -> tuple[int, Any]:
        req = urllib.request.Request(self.base + path, method="POST",
                                     data=json.dumps(body).encode())
        sent = {"Content-Type": "application/json", "X-Grid-Token": "t0ken",
                "Origin": self.base}
        sent.update(headers)
        for k, v in sent.items():
            if v:
                req.add_header(k, v)
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as err:
            with err:
                return err.code, json.loads(err.read())

    def test_inspect_http_replaces_only_known_unadmitted_failures(self):
        with urllib.request.urlopen(self.base + "/api/pack") as response:
            instance = json.loads(response.read())["pack"]["serverInstance"]
        body = {"name": "inspect", "requestId": "known-failure",
                "source": {"instance": instance, "run": "missing",
                           "generation": 0},
                "constraints": [{"param": "threshold", "values": [0.5]}]}
        code, failed = self.post("/api/experiment/inspect", body)
        self.assertEqual(code, 400)
        self.assertEqual(failed["intentState"], "failed")
        self.assertTrue(failed["canReplace"])
        with mock.patch("grid.inspect_run.launch",
                        side_effect=OSError("outcome unknown")):
            code, unknown = self.post("/api/experiment/inspect", {
                **body, "requestId": "transport-lost"})
        self.assertEqual(code, 400)
        self.assertEqual(unknown["intentState"], "unknown")
        self.assertFalse(unknown["canReplace"])

    def test_a_write_needs_the_token_the_origin_and_json(self) -> None:
        ok = {"text": manifest_text()}
        self.assertEqual(self.post("/api/experiment/validate", ok),
                         (200, {"errors": [], "schemaErrors": [],
                                "executionErrors": [],
                                "executionChecked": True}))
        for headers, why in (({"X-Grid-Token": ""}, "token"),
                             ({"X-Grid-Token": "nope"}, "token"),
                             ({"Origin": "http://evil.example"}, "origin"),
                             ({"Sec-Fetch-Site": "cross-site"}, "site"),
                             ({"Content-Type": "text/plain"}, "JSON")):
            code, body = self.post("/api/experiment/validate", ok, **headers)
            self.assertEqual(code, 403, headers)
            self.assertIn(why, body["error"])
        self.assertEqual(self.post("/api/experiment/nothing", ok)[0], 404)
        code, body = self.post("/api/experiment/create",
                               {"name": "x", "template": "nothing"})
        self.assertEqual((code, body["error"]), (400,
                                                 "Limen has no template "
                                                 "'nothing'"))

    def get(self, path: str, host: str) -> int:
        req = urllib.request.Request(self.base + path,
                                     headers={"Host": host})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status
        except urllib.error.HTTPError as err:
            with err:
                return err.code

    def test_only_this_servers_own_address_is_answered(self) -> None:
        port = self.base.rsplit(":", 1)[1]
        for host in ("127.0.0.1:" + port, "localhost:" + port, "localhost",
                     "[::1]:" + port, "10.0.0.5:" + port):
            self.assertEqual(self.get("/", host), 200, host)
            self.assertEqual(self.get("/api/experiment", host), 200, host)
        # a name another site's DNS could point here (DNS rebinding)
        for host in ("evil.example:" + port, "evil.example", "",
                     "127.0.0.1.evil.example:" + port):
            self.assertEqual(self.get("/", host), 403, host)
            self.assertEqual(self.get("/api/experiment", host), 403, host)
        code, body = self.post("/api/experiment/validate",
                               {"text": "a: 1\n"},
                               Host="evil.example:" + port,
                               Origin="http://evil.example:" + port)
        self.assertEqual(code, 403)
        self.assertIn("address", body["error"])
        self.assertTrue(direct_host("[fe80::1]"))
        self.assertFalse(direct_host("[::1]x"))

    def test_the_project_reads_without_a_token(self) -> None:
        with urllib.request.urlopen(self.base + "/api/experiment") as res:
            state = json.loads(res.read())
        self.assertEqual(state["limen"]["version"], "5.20.0")
        self.assertEqual(state["experiments"], [])

    def test_configured_https_origin_keeps_host_and_write_protections(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.httpd = serve(Sweep("s"), lambda: b"page", "127.0.0.1", 0,
                           Project(self.tmp, FAKE), "t0ken",
                           public_origin="https://GRID.VAQUUM.FI:443/")
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        host, port = self.httpd.server_address[:2]
        self.base = "http://%s:%d" % (host, port)
        self.assertEqual(self.get("/", "grid.vaquum.fi"), 200)
        self.assertEqual(self.get("/api/experiment", "grid.vaquum.fi"), 200)
        self.assertEqual(self.get("/api/health", "localhost"), 200)
        self.assertEqual(self.get("/", "other.vaquum.fi"), 403)
        body = {"text": manifest_text()}
        headers = {"Host": "grid.vaquum.fi",
                   "Origin": "https://grid.vaquum.fi"}
        self.assertEqual(self.post("/api/experiment/validate", body,
                                   **headers), (200, {
                                "errors": [], "schemaErrors": [],
                                "executionErrors": [],
                                "executionChecked": True}))
        self.assertEqual(self.post("/api/experiment/validate", body),
                         (200, {"errors": [], "schemaErrors": [],
                                "executionErrors": [],
                                "executionChecked": True}))
        for changes in ({"Origin": "http://grid.vaquum.fi"},
                        {"Origin": "https://other.vaquum.fi"},
                        {"Host": "other.vaquum.fi"},
                        {"X-Grid-Token": ""}):
            self.assertEqual(self.post("/api/experiment/validate", body,
                                       **(headers | changes))[0], 403)

    def test_public_origin_is_an_origin_not_a_url_with_credentials(self):
        for origin in ("grid.vaquum.fi", "ftp://grid.vaquum.fi",
                       "https://user@grid.vaquum.fi",
                       "https://grid.vaquum.fi/path",
                       "https://grid.vaquum.fi?query=1",
                       "https://grid.vaquum.fi#fragment"):
            with self.assertRaises(ValueError):
                serve(Sweep("s"), lambda: b"page", "127.0.0.1", 0,
                      public_origin=origin)


class OpenedWhileServing(unittest.TestCase):
    def test_a_run_folder_of_shards_opens_as_one_run(self) -> None:
        tmp = tempfile.mkdtemp(prefix="grid-open-")
        try:
            os.makedirs(os.path.join(tmp, "manifests"))
            with open(os.path.join(tmp, "limen.toml"), "w") as f:
                f.write("[store]\n")
            os.environ["FAKE_LIMEN_PACE"] = "0"
            p = Project(tmp, FAKE)
            p.create("exp", template="lightgbm_binary")
            rid = p.start("exp", 10, 2, True, True)
            wait(lambda: all(s["state"] == "finished" for s in next(
                r for r in p.runs() if r["id"] == rid)["shards"]))
            args = argparse.Namespace(project=tmp, limen=None, results=None,
                                      name=None, ssh=None, as_=None, log=None,
                                      run=None, label=None)
            w = Wiring(args, follow=False)
            sweep = w.build()
            self.assertEqual((sweep.name, sweep.runs),
                             (os.path.basename(tmp), []))
            folder = os.path.join(tmp, rid)
            run_id = w.open_limen(rid, [os.path.join(folder, "s1"),
                                        os.path.join(folder, "s2")], 10)
            w.read_once()
            run = sweep.runs[0]
            self.assertEqual((run_id, run.id, run.shards), ("p1", "p1",
                                                            ["s1", "s2"]))
            self.assertEqual(run.label, rid.removeprefix("results/dev/"))
            self.assertEqual(run.store.rows, 10)
            assert run.experiment is not None
            self.assertEqual([lb for lb, _ in run.experiment["shards"]],
                             ["s1", "s2"])
            # the rows the whole run plans go with it to the page
            self.assertEqual(run.experiment["planned"], 10)
            with self.assertRaisesRegex(ValueError, "no metadata.json"):
                w.open_limen("manifests", [os.path.join(tmp, "manifests")])
            # a refused run takes no id
            self.assertEqual(w.open_limen(rid, [os.path.join(folder, "s1")]),
                             "p2")
        finally:
            os.environ.pop("FAKE_LIMEN_PACE", None)
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
