"""Making and running Limen experiments from the page (the Experiment
view), in a Limen project: a folder with ``limen.toml``, its working
manifests in ``manifests/`` and the runs ``limen run`` writes in
``results/``.

Grid reaches Limen only through its command line, run in the project:
``limen validate`` checks a manifest, ``limen list-templates`` and ``limen
init`` start one, ``limen run`` runs it and ``limen run --resume`` resumes
it. A manifest the page accepts is therefore one ``limen run`` accepts, and
nothing of Limen runs inside Grid.

A run Grid starts is a folder, ``results/[dev/]<experiment>/<stamp>/``,
with a result directory per shard (``s1``, ``s2``, ...): ``limen run``
side by side on copies of the experiment's manifest that differ in their
search seed, their share of the rounds and their output path, which Grid
reads as one run. The folder also keeps the manifest as it was started
(``experiment.yaml``), the copies (``manifests/``), each shard's output
(``logs/``) and the run's record (``grid-run.json``): when it started,
each shard's process and how it ended.

A manifest is edited as text, so its comments and spelling stay as
written: ``get_value`` and ``set_values`` read and write the plain values
of block mappings (``uel.search_strategy.seed``) line by line, and refuse
a mapping written inline.
"""

from __future__ import annotations

import csv
import difflib
import gzip
import hashlib
import json
import os
import random
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any, cast

from .capacity import effective_cpus
from .provenance import launch_identity
from .recording import (
    GROUPS,
    infer_recording,
    manifest_values,
    mark_manifest,
    policy,
    unmark_manifest,
)
from .retention import (
    check_resume_recording,
    check_training_sources,
    descriptor,
    materialize_in_place,
    open_results,
    results_path,
)
from .round_storage import round_path
from .serving import ACTIVE, active, series_for

Json = dict[str, Any]

RECORD = "grid-run.json"
BASE_COPY = "experiment.yaml"
COHORTS = "cohorts"     # the project's predictors, each a folder
COHORT = "cohort.json"
# Limen's Trainer and Cohort, run in Limen's own Python (Grid never
# imports it)
WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "limen_cohort.py")
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}\Z")
# the thread pools a round's libraries size from these; a shard gets its
# share of the cores, as threads past the cores cost more than they give
THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
               "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")
CLI_TIMEOUT = 180.0
MAX_ROUNDS = 10_000_000

# ---------------------------------------------------------------------------
# A manifest's plain values, as text

_KEY = re.compile(r"^(?P<indent> *)(?P<quote>['\"]?)"
                  r"(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)(?P=quote)[ \t]*:"
                  r"(?P<rest>(?:[ \t].*)?)$")


def _content(line: str) -> bool:
    s = line.strip()
    return bool(s) and not s.startswith("#")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _comment_at(text: str) -> int:
    """Where a value's comment starts: a # after a space (or first),
    outside quotes; -1 when it has none."""
    quote = ""
    for i, c in enumerate(text):
        if quote:
            if c == quote:
                quote = ""
            continue
        if c in "\"'":
            quote = c
        elif c == "#" and (i == 0 or text[i - 1].isspace()):
            return i
    return -1


def _written(rest: str) -> str:
    """A key's value as written on its line, without its comment."""
    c = _comment_at(rest)
    return (rest[:c] if c >= 0 else rest).strip()


def _block_end(lines: list[str], start: int, indent: int) -> int:
    """The line after the last content line deeper than ``indent`` below
    line ``start``: the end of that key's block. Blank and comment lines
    after it belong to what follows."""
    end = start + 1
    for i in range(start + 1, len(lines)):
        if not _content(lines[i]):
            continue
        if _indent(lines[i]) <= indent:
            break
        end = i + 1
    return end


def _find(lines: list[str], lo: int, hi: int, indent: int,
          key: str) -> int | None:
    for i in range(lo, hi):
        m = _KEY.match(lines[i])
        if m and len(m["indent"]) == indent and m["key"] == key:
            return i
    return None


def _mapping(lines: list[str], path: list[str],
             create: bool) -> tuple[int, int, int] | None:
    """The lines [lo, hi) of the block mapping at ``path`` (keys from the
    top), and its keys' indent; None when a key is missing, unless
    ``create`` adds it at the end of its parent. A mapping written inline
    (``uel: {n_permutations: 5}``) cannot be edited line by line."""
    lo, hi, indent = 0, len(lines), 0
    for depth, key in enumerate(path):
        i = _find(lines, lo, hi, indent, key)
        if i is None:
            if not create:
                return None
            lines.insert(hi, " " * indent + key + ":")
            i = hi
        m = _KEY.match(lines[i])
        assert m is not None
        if _written(m["rest"]):
            raise ValueError("%s is written inline (%s); Grid edits a "
                             "manifest's mappings written as blocks"
                             % (".".join(path[:depth + 1]),
                                _written(m["rest"])))
        end = _block_end(lines, i, indent)
        child = indent + 2
        for j in range(i + 1, end):
            if _content(lines[j]):
                child = _indent(lines[j])
                break
        lo, hi, indent = i + 1, end, child
    return lo, hi, indent


def _scalar(written: str) -> str:
    """A plain value as text: quotes taken off."""
    if len(written) >= 2 and written[0] == written[-1] == '"':
        try:
            loaded: Any = json.loads(written)
            if isinstance(loaded, str):
                return loaded
        except ValueError:
            pass
    if len(written) >= 2 and written[0] == written[-1] == "'":
        return written[1:-1].replace("''", "'")
    return written


def _lines(text: str) -> tuple[list[str], bool]:
    lines = text.split("\n")
    ends = len(lines) > 1 and lines[-1] == ""
    if ends:
        lines.pop()
    return lines, ends


def get_value(text: str, dotted: str) -> str | None:
    """The plain value at a dotted path (``metadata.mode``) as text, or None
    where the manifest has none (or writes the mapping inline)."""
    lines, _ = _lines(text)
    *path, key = dotted.split(".")
    try:
        span = _mapping(lines, path, create=False)
    except ValueError:
        return None
    if span is None:
        return None
    lo, hi, indent = span
    i = _find(lines, lo, hi, indent, key)
    if i is None:
        return None
    m = _KEY.match(lines[i])
    assert m is not None
    return _scalar(_written(m["rest"])) or None


def _version_at_least(version: str, minimum: tuple[int, ...]) -> bool:
    # Compare release components while accepting pre/post/dev/local builds.
    match = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?"
                     r"(?=$|[.+-]|(?:a|b|rc)\d)", version)
    return bool(match and tuple(int(n or 0) for n in match.groups()) >=
                minimum + (0,) * (3 - len(minimum)))


def manifest_workers(text: str) -> int:
    raw = get_value(text, "uel.workers")
    try:
        workers = 1 if raw is None else int(raw)
    except ValueError:
        workers = 0
    if workers < 1:
        raise ValueError("uel.workers must be a positive integer")
    return workers


def yaml_text(value: object) -> str:
    """A value as YAML writes it plainly: true/false, a number, or a string
    in double quotes."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return json.dumps(str(value))


def set_values(text: str, values: dict[str, object]) -> str:
    """The manifest with each dotted path set to its value: the line that
    holds it rewritten (its comment kept), or a line added at the end of
    its mapping, the mapping too when it is missing. Everything else stays
    as written."""
    lines, ends = _lines(text)
    for dotted, value in values.items():
        *path, key = dotted.split(".")
        span = _mapping(lines, path, create=True)
        assert span is not None
        lo, hi, indent = span
        i = _find(lines, lo, hi, indent, key)
        if i is None:
            lines.insert(hi, "%s%s: %s" % (" " * indent, key,
                                           yaml_text(value)))
            continue
        m = _KEY.match(lines[i])
        assert m is not None
        if not _written(m["rest"]) and _block_end(lines, i, indent) > i + 1:
            raise ValueError("%s holds a mapping, not a value" % dotted)
        c = _comment_at(m["rest"])
        comment = "  " + m["rest"][c:].strip() if c >= 0 else ""
        lines[i] = "%s%s: %s%s" % (m["indent"], key, yaml_text(value),
                                   comment)
    return "\n".join(lines) + ("\n" if ends else "")


def remove_value(text: str, dotted: str) -> str:
    """The manifest without the plain value at a dotted path (its line
    gone); unchanged when it has none."""
    lines, ends = _lines(text)
    *path, key = dotted.split(".")
    try:
        span = _mapping(lines, path, create=False)
    except ValueError:
        return text
    if span is None:
        return text
    lo, hi, indent = span
    i = _find(lines, lo, hi, indent, key)
    if i is None or _block_end(lines, i, indent) > i + 1:
        return text
    del lines[i]
    return "\n".join(lines) + ("\n" if ends else "")


def set_parameter_values(text: str, params: Json) -> str:
    """Replace explicit native parameter domains without rewriting YAML."""
    lines = text.splitlines()
    for name, values in params.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name):
            raise ValueError("parameter spelling cannot be rewritten safely")
        span = _mapping(lines, ["sfd", "params"], create=False)
        if span is None:
            raise ValueError("source parameters are not block mappings")
        lo, hi, indent = span
        index = _find(lines, lo, hi, indent, name)
        if index is None:
            raise ValueError("source parameter is absent from exact manifest")
        end = index + 1
        for following in range(index + 1, len(lines)):
            if not _content(lines[following]):
                continue
            depth = _indent(lines[following])
            item = re.match(r"^\s*-(?:\s|$)", lines[following])
            if depth < indent or depth == indent and not item:
                break
            end = following + 1
        lines[index:end] = [" " * indent + name + ": " + json.dumps(
            values, sort_keys=True, allow_nan=False, separators=(",", ":"))]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# What `limen validate` says

_ERROR = re.compile(r"^ {2}(?:PARSE ERROR|ERROR)"
                    r"(?: +\[(?P<path>.+?)\](?= \(line |: ))?"
                    r"(?: \(line (?P<line>\d+)\))?"
                    r": (?P<message>.*)$")


def validation_errors(output: str) -> list[Json]:
    """``limen validate``'s problems: each its line (or None), the path it
    names (or ""), and its message, with the lines a parse error runs on
    to."""
    out: list[Json] = []
    current: Json | None = None
    for line in output.splitlines():
        m = _ERROR.match(line)
        if m:
            current = {"line": int(m["line"]) if m["line"] else None,
                       "path": m["path"] or "", "message": m["message"]}
            out.append(current)
            continue
        s = line.strip()
        if current is not None and s and not s.startswith(("✗", "✓")):
            current["message"] = str(current["message"]) + "\n" + \
                line.rstrip()
    return out


# ---------------------------------------------------------------------------
# The project


def _now() -> float:
    return round(time.time(), 3)


def _write_json(path: str, obj: Json) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, path)


def _write_text(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _write_new(path: str, text: str) -> None:
    """Write a file that must not exist yet; refused when another write
    made it first."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError as err:
        raise ValueError("%s exists already" % os.path.basename(path)) from err
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def _version_of(text: str) -> str:
    """A manifest's version: what a save must find on disk to write over
    it."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _read_json(path: str) -> Json | None:
    try:
        with open(path, encoding="utf-8") as f:
            loaded: Any = json.load(f)
    except (OSError, ValueError):
        return None
    return cast(Json, loaded) if isinstance(loaded, dict) else None


def _alive(pid: int, needle: str) -> bool:
    """Whether process ``pid`` still runs and is the one meant: its command
    line holds ``needle`` (a process id can be reused)."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    except OSError:
        return False
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return True
    return needle in out.stdout


def _tail(path: str, lines: int = 6) -> str | None:
    """The last lines of a log, for a shard that failed."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4096))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    kept = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(kept[-lines:]) or None


def _listdir(path: str) -> list[str]:
    """A folder's entries; none when it is gone (removed while listed)."""
    try:
        return os.listdir(path)
    except OSError:
        return []


def _progress(log: str) -> Json | None:
    """The cohort worker's last word on its training, from its log."""
    tail = _tail(log, 20) or ""
    for line in reversed(tail.splitlines()):
        try:
            got: Any = json.loads(line)
        except ValueError:
            continue
        if isinstance(got, dict) and cast(Json, got).get("stage") == "train":
            return {"member": cast(Json, got).get("member"),
                    "of": cast(Json, got).get("of")}
    return None


def _slim(source: str, dst: str, records: list[Json]) -> None:
    """A slim result directory of ``records``, rounds of the result
    directory ``source``: its metadata and manifest copy, their lines of
    round_data.jsonl and their rows of results.csv, so Limen does not parse
    a whole run's rounds."""
    check_training_sources(source)
    os.mkdir(dst)
    metadata = _read_json(os.path.join(source, "metadata.json"))
    if metadata is None:
        raise ValueError("Invalid training source metadata")
    # Records are hydrated; export a legacy JSONL directory for Trainer.
    metadata.pop("round_storage", None)
    _write_json(os.path.join(dst, "metadata.json"), metadata)
    for entry in _listdir(source):
        if entry.endswith((".yaml", ".yml")):
            shutil.copyfile(os.path.join(source, entry),
                            os.path.join(dst, entry))
    with open(os.path.join(dst, "round_data.jsonl"), "w",
              encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")
    _rows_of(os.path.join(source, "results.csv"),
             os.path.join(dst, "results.csv"),
             {str(r.get("round_id")) for r in records})


def _rows_of(src: str, dst: str, ids: set[str]) -> None:
    """results.csv's header and the rows of ``ids`` (its ``id`` column), as
    written; none when the directory has no results.csv."""
    actual = results_path(os.path.dirname(src)) \
        if os.path.basename(src) == "results.csv" else src
    if not os.path.isfile(actual):
        return
    with open_results(actual) as f, \
            open(dst, "w", encoding="utf-8", newline="") as out:
        reader = csv.reader(f)
        writer = csv.writer(out)
        header = next(reader, None)
        if header is None:
            return
        writer.writerow(header)
        if "id" not in header:
            return
        at = header.index("id")
        for row in reader:
            if len(row) > at and row[at] in ids:
                writer.writerow(row)


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else "%s and %s" % (
        ", ".join(items[:-1]), items[-1])


# opens a run in the sweep: (its folder in the project, the result
# directories to read) -> the sweep's id for it
# opens a run in the sweep: its key, its result directories and the rows
# the whole run plans (None: as its directories' manifests say)
OpenFn = Callable[[str, list[str], int | None], str]


class Project:
    """A Limen project the page makes and runs experiments in."""

    def __init__(self, root: str, cli: str) -> None:
        self.root = os.path.abspath(root)
        if not os.path.isfile(os.path.join(self.root, "limen.toml")):
            raise ValueError("%s has no limen.toml: not a Limen project "
                             "(make one with `limen new NAME`)" % self.root)
        self.cli = cli
        self.lock = threading.Lock()
        self.version = self._version()
        self.templates = self._templates()
        self.cores = effective_cpus()
        # runs opened in the sweep: run id -> the sweep's run id; the
        # function that opens one (set by the server's wiring); and why a
        # run did not open, or opened without a shard
        self.opened: dict[str, str] = {}
        self.opener: OpenFn | None = None
        self.open_lock = threading.Lock()
        self.notes: dict[str, str] = {}
        # the Python Limen is installed in, which runs the cohort worker
        # (set by the server's wiring)
        self.python: str | None = None
        self.procs: dict[tuple[str, str], subprocess.Popen[bytes]] = {}
        # each predictor's watcher, until its worker has ended and been read
        self.watchers: dict[str, threading.Thread] = {}
        # results.csv -> (bytes read, mtime, inode, records, in a quote,
        # the bytes read last)
        self.counts: dict[str, tuple[int, float, int, int, bool, bytes]] = {}
        # manifest -> (mtime_ns, size, version)
        self.versions: dict[str, tuple[int, int, str]] = {}
        self.names: dict[str, tuple[float, str | None, int | None]] = {}
        self.discovery_stop = threading.Event()
        self._adopt()

    # -- the command line ---------------------------------------------------
    def _limen(self, *args: str, timeout: float = CLI_TIMEOUT
               ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run([self.cli, *args], cwd=self.root,
                                  capture_output=True, text=True,
                                  timeout=timeout, stdin=subprocess.DEVNULL)
        except FileNotFoundError as err:
            raise ValueError("no limen command at %s" % self.cli) from err
        except subprocess.TimeoutExpired as err:
            raise ValueError("limen %s did not answer in %d s"
                             % (args[0], int(timeout))) from err

    def _version(self) -> str:
        out = self._limen("--version", timeout=60)
        m = re.search(r"version (\S+)", out.stdout)
        if out.returncode != 0 or not m:
            raise ValueError("%s --version did not say its version: %s"
                             % (self.cli, (out.stdout + out.stderr)[-300:]))
        return m.group(1)

    def _templates(self) -> list[Json]:
        out = self._limen("list-templates", timeout=60)
        if out.returncode != 0:
            raise ValueError("%s list-templates failed: %s" % (
                self.cli, (out.stdout + out.stderr).strip()[-300:]))
        found: list[Json] = []
        for line in out.stdout.splitlines():
            m = re.match(r"^ {2}(\S+)\s{2,}(.*)$", line)
            if m:
                found.append({"name": m.group(1), "about": m.group(2)})
        return found

    def schema_errors(self, text: str) -> list[Json]:
        """The manifest's problems as ``limen validate`` finds them; none
        when it passes."""
        fd, path = tempfile.mkstemp(suffix=".yaml", prefix="grid-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            out = self._limen("validate", path)
        finally:
            os.unlink(path)
        if out.returncode == 0:
            return []
        errors = validation_errors(out.stdout)
        if not errors:
            errors = [{"line": None, "path": "",
                       "message": (out.stdout + out.stderr).strip()[-600:]
                       or "limen validate failed without saying why"}]
        return errors

    def capabilities(self) -> Json:
        return {"parallelRounds": _version_at_least(self.version, (5, 25)),
                "parallelFactorize": False,
                "factorizedRandom": False,
                "factorizedGridRequiresUnshuffled": True,
                "ruleTemporalReferences": _version_at_least(
                    self.version, (5, 29, 1)),
                "recordingPolicy": _version_at_least(self.version, (5, 30)),
                "recordingModes": _version_at_least(self.version, (5, 30, 2)),
                "defaultRecordingMode": "sweep",
                "parallelRequiresPrepEachRound": True,
                "shardsRequireRandomSearch": True,
                "cpuBudget": self.cores,
                "preflight": "declarative execution compatibility; data and "
                             "custom runner code are checked by Limen"}

    def execution_errors(self, text: str) -> list[Json]:
        errors: list[Json] = []

        def problem(path: str, message: str, line: int | None = None) -> None:
            errors.append({"line": line, "path": path, "message": message})

        try:
            _mapping(text.splitlines(), ["uel"], create=False)
        except ValueError as exc:
            problem("uel", str(exc) + "; use block mappings for preflight")
            return errors
        try:
            workers = manifest_workers(text)
        except ValueError as exc:
            problem("uel.workers", str(exc))
            return errors
        if workers > self.cores:
            problem("uel.workers", "uel.workers exceeds the effective CPU "
                    "budget (%d); reduce workers" % self.cores)
        factorize = (get_value(text, "uel.factorize") or "").lower() == "true"
        if factorize:
            search = get_value(text, "uel.search_strategy.type")
            shuffled = (get_value(text, "uel.search_strategy.shuffle") or "")
            if search != "grid" or shuffled.lower() == "true":
                problem("uel.factorize", "factorize requires an unshuffled "
                        "grid search; factorized random sampling needs "
                        "upstream Limen support. Use grid without shuffle "
                        "or disable factorize for random sampling")
        if workers > 1:
            if not self.capabilities()["parallelRounds"]:
                problem("uel.workers", "uel.workers > 1 needs Limen >= "
                        "5.25.0; use workers: 1 or upgrade Limen")
            if factorize:
                problem("uel.factorize", "uel.factorize: true cannot run "
                        "with uel.workers > 1; use workers: 1 for factorized "
                        "grid search, or disable factorize")
            if (get_value(text, "uel.prep_each_round") or "").lower() \
                    != "true":
                problem("uel.prep_each_round", "uel.workers > 1 requires "
                        "uel.prep_each_round: true; otherwise use workers: 1")
        if get_value(text, "sfd.manifest.type") == "rule_based" and \
                not self.capabilities()["ruleTemporalReferences"]:
            lines = text.splitlines()
            try:
                span = _mapping(lines, ["sfd", "manifest", "strategy"],
                                create=False)
            except ValueError as exc:
                problem("sfd.manifest.strategy", str(exc) +
                        "; use block fields for rule preflight")
                span = None
            condition_indent: int | None = None
            item_indent: int | None = None
            for i in range(span[0], span[1]) if span else range(0):
                key = _KEY.match(lines[i])
                item = re.match(r"^( *)-\s*(.*)$", lines[i])
                unsupported = False
                if key and key["key"] == "conditions":
                    condition_indent = len(key["indent"])
                    item_indent = None
                    unsupported = bool(_written(key["rest"]))
                elif condition_indent is not None and _content(lines[i]):
                    indent = _indent(lines[i])
                    if indent <= condition_indent and not item:
                        condition_indent = None
                    elif item_indent is None:
                        if item is None:
                            unsupported = True
                            condition_indent = None
                        else:
                            item_indent = len(item[1])
                    # A scalar expression can contain a deeper unary '-'.
                    # Only condition items must start with a mapping key.
                    if item and indent == item_indent:
                        unsupported = _KEY.match(item[2]) is None
                if unsupported:
                    problem("sfd.manifest.strategy.conditions",
                            "use block condition fields with the first "
                            "key after '-' for execution preflight", i + 1)
                temporal = re.match(
                    r"^\s*(?:-\s+)?(?P<quote>['\"]?)"
                    r"(?P<field>recency_n|persistence_n)(?P=quote)\s*:"
                    r"(?P<rest>.*)$",
                    lines[i])
                if temporal is None:
                    continue
                field, rest = temporal["field"], temporal["rest"]
                value = _scalar(_written(rest))
                try:
                    count = int(value)
                except ValueError:
                    count = 0
                if count < 1:
                    reason = ("parameter references require upstream Limen "
                              "support; use a constant positive integer"
                              if "{" in value else
                              "must be a constant positive integer")
                    problem("sfd.manifest.strategy.conditions." + field,
                            field + " " + reason, i + 1)
        return errors

    def validation(self, text: str) -> Json:
        schema = self.schema_errors(text)
        execution = [] if schema else self.execution_errors(text)
        return {"errors": schema + execution, "schemaErrors": schema,
                "executionErrors": execution,
                "executionChecked": not bool(schema)}

    def validate(self, text: str) -> list[Json]:
        return self.validation(text)["errors"]

    # -- experiments: the working manifests ---------------------------------
    def _manifest_path(self, name: str) -> str:
        """The experiment's working manifest: manifests/NAME.yaml, or the
        NAME.yml it is written as."""
        if not NAME.match(name):
            raise ValueError("an experiment's name is letters, digits, _ and "
                             "-, at most 64; got %r" % name)
        base = os.path.join(self.root, "manifests", name)
        if not os.path.isfile(base + ".yaml") and \
                os.path.isfile(base + ".yml"):
            return base + ".yml"
        return base + ".yaml"

    def manifest(self, name: str) -> Json:
        """The experiment's manifest and its version, from one read, so the
        two belong together."""
        path = self._manifest_path(name)
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except FileNotFoundError as err:
            raise ValueError("no experiment %s in manifests/" % name) from err
        return {"name": name, "text": text, "version": _version_of(text)}

    def _file_version(self, path: str) -> str | None:
        """A manifest file's version, read again only when it changes."""
        try:
            st = os.stat(path)
        except OSError:
            return None
        seen = self.versions.get(path)
        if seen and seen[0] == st.st_mtime_ns and seen[1] == st.st_size:
            return seen[2]
        try:
            with open(path, encoding="utf-8") as f:
                version = _version_of(f.read())
        except (OSError, UnicodeDecodeError):
            return None
        self.versions[path] = (st.st_mtime_ns, st.st_size, version)
        return version

    def save(self, name: str, text: str, version: object) -> str:
        """Write the experiment's manifest; refused unless the file still
        holds what the page read (``version``), so nothing written since,
        here or elsewhere, is lost. Its new version."""
        if not isinstance(version, str):
            raise ValueError("a save names the version of the manifest it "
                             "read")
        path = self._manifest_path(name)
        with self.lock:
            try:
                with open(path, encoding="utf-8") as f:
                    now: str | None = f.read()
            except FileNotFoundError:
                now = None
            if now is not None and _version_of(now) != version:
                raise ValueError("%s changed on disk since it was opened; "
                                 "open it again" % self._rel(path))
            _write_text(path, text)
        return _version_of(text)

    def create(self, name: str, template: object = None,
               text: object = None) -> str:
        self.create_versioned(name, template, text)
        return name

    def create_versioned(self, name: str, template: object = None,
                         text: object = None) -> Json:
        """A new experiment: from one of Limen's templates (``limen init``),
        or manifest text, with the version of the exact bytes created."""
        path = self._manifest_path(name)
        if os.path.exists(path):
            raise ValueError("%s exists already" % self._rel(path))
        if isinstance(template, str):
            if template not in {t["name"] for t in self.templates}:
                raise ValueError("Limen has no template %r" % template)
            text = self._from_template(name, template)
        elif not isinstance(text, str) or not text.strip():
            raise ValueError("a new experiment starts from a template or "
                             "from a manifest's text")
        # the output path of the run it came from is that run's
        body = remove_value(set_values(text, {"metadata.name": name}),
                            "uel.output_path")
        with self.lock:
            # the name is the first create's: another one finds it taken
            path = self._manifest_path(name)
            if os.path.exists(path):
                raise ValueError("%s exists already" % self._rel(path))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            _write_new(path, body)
        return {"name": name, "version": _version_of(body)}

    def _from_template(self, name: str, template: str) -> str:
        """A template's manifest as ``limen init`` writes it, made apart
        from manifests/ (create writes it there)."""
        tmp = tempfile.mkdtemp(prefix="grid-init-")
        try:
            path = os.path.join(tmp, name + ".yaml")
            out = self._limen("init", path, "--template", template)
            if out.returncode != 0 or not os.path.isfile(path):
                raise ValueError("limen init failed: %s"
                                 % (out.stdout + out.stderr).strip()[-400:])
            with open(path, encoding="utf-8") as f:
                return f.read()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def experiments(self, runs: list[Json]) -> list[Json]:
        """The working manifests, and the experiments only runs name, each
        with its runs, newest first."""
        folder = os.path.join(self.root, "manifests")
        names: dict[str, Json] = {}
        if os.path.isdir(folder):
            for entry in sorted(os.listdir(folder)):
                stem, ext = os.path.splitext(entry)
                path = os.path.join(folder, entry)
                # NAME.yaml before NAME.yml, as _manifest_path reads it
                if ext in (".yaml", ".yml") and os.path.isfile(path) and \
                        NAME.match(stem) and stem not in names:
                    names[stem] = {"name": stem, "file": "manifests/" + entry,
                                   "version": self._file_version(path),
                                   "runs": []}
        for r in runs:
            name = str(r["experiment"])
            names.setdefault(name, {"name": name, "file": None,
                                    "version": None,
                                    "runs": []})["runs"].append(r["id"])
        return sorted(names.values(), key=lambda e: str(e["name"]))

    # -- runs ---------------------------------------------------------------
    def _rows(self, results: str) -> int:
        """The rounds a results.csv holds: its whole records less the
        header (a line break inside a quoted field ends no record). Read
        on from where the last count stopped while the file grows; counted
        again when what was counted has changed (the file shortened,
        replaced, or written again in place: the bytes read last are no
        longer where they were)."""
        if os.path.basename(results) == "results.csv":
            results = results_path(os.path.dirname(results))
        compressed = results.endswith(".gz")
        try:
            st = os.stat(results)
        except OSError:
            return 0
        seen = self.counts.get(results)
        if seen is not None and seen[2] == st.st_ino and \
                seen[0] == st.st_size and seen[1] == st.st_mtime:
            return max(0, seen[3] - 1)
        try:
            opener = gzip.open if compressed else open
            with opener(results, "rb") as f:
                pos, records, quoted, last = 0, 0, False, b""
                if not compressed and seen is not None and \
                        seen[2] == st.st_ino and st.st_size >= seen[0]:
                    f.seek(seen[0] - len(seen[5]))
                    if f.read(len(seen[5])) == seen[5]:
                        pos, records, quoted, last = seen[0], seen[3], \
                            seen[4], seen[5]
                f.seek(pos)
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    pos += len(chunk)
                    last = (last + chunk)[-64:]
                    parts = chunk.split(b"\n")
                    for part in parts[:-1]:
                        if part.count(b'"') % 2:
                            quoted = not quoted
                        if not quoted:
                            records += 1
                    if parts[-1].count(b'"') % 2:
                        quoted = not quoted
        except OSError:
            return 0
        self.counts[results] = (st.st_size if compressed else pos,
                                st.st_mtime, st.st_ino, records, quoted,
                                last)
        return max(0, records - 1)

    def _meta(self, directory: str) -> tuple[str | None, int | None]:
        """A Limen result directory's experiment name and planned rounds,
        from its metadata.json (read again only when it changes)."""
        path = os.path.join(directory, "metadata.json")
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return None, None
        seen = self.names.get(path)
        if seen and seen[0] == mtime:
            return seen[1], seen[2]
        meta = _read_json(path) or {}
        ref: Any = meta.get("yaml_reference")
        name: str | None = None
        planned: int | None = None
        if isinstance(ref, dict):
            md: Any = cast(Json, ref).get("metadata")
            if isinstance(md, dict) and isinstance(cast(Json, md).get("name"),
                                                   str):
                name = str(cast(Json, md)["name"])
            uel: Any = cast(Json, ref).get("uel")
            if isinstance(uel, dict) and isinstance(
                    cast(Json, uel).get("n_permutations"), int):
                planned = int(cast(Json, uel)["n_permutations"])
        self.names[path] = (mtime, name, planned)
        return name, planned

    def _run_folders(self, strict: bool = False) -> list[tuple[str, str]]:
        """Every run under results/: (its folder, "grid" or "limen"). A
        folder Grid started holds grid-run.json; any other result directory
        (``limen run`` from a shell, or a committed manifest's) is a run of
        one directory."""
        def listing(path: str) -> list[str]:
            if not strict:
                return _listdir(path)
            try:
                return os.listdir(path)
            except FileNotFoundError:
                return []

        def has(path: str, directory: bool = False) -> bool:
            if not strict:
                return os.path.isdir(path) if directory else \
                    os.path.isfile(path)
            try:
                mode = os.stat(path).st_mode
            except FileNotFoundError:
                return False
            return stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)

        out: list[tuple[str, str]] = []
        for base in ("results/dev", "results"):
            top = os.path.join(self.root, base)
            if not has(top, directory=True):
                continue
            for a in sorted(listing(top)):
                p1 = os.path.join(top, a)
                if base == "results" and a == "dev" or \
                        not has(p1, directory=True):
                    continue
                if has(os.path.join(p1, "metadata.json")):
                    out.append((p1, "limen"))
                    continue
                for b in sorted(listing(p1)):
                    p2 = os.path.join(p1, b)
                    if has(os.path.join(p2, RECORD)):
                        out.append((p2, "grid"))
                    elif has(os.path.join(p2, "metadata.json")):
                        out.append((p2, "limen"))
        return out

    def _rel(self, path: str) -> str:
        return os.path.relpath(path, self.root)

    def _folder(self, run_id: object) -> str:
        """A run's folder from its id (its path in the project), refused
        unless it is one of the project's runs."""
        if not isinstance(run_id, str):
            raise ValueError("a run is named by its folder in the project")
        for folder, _ in self._run_folders():
            if self._rel(folder) == run_id:
                return folder
        raise ValueError("no run %r in the project" % run_id)

    def catalog(self) -> list[Json]:
        """Recorded identities and lifecycle, without reading result rows."""
        out: list[Json] = []
        for folder, kind in self._run_folders():
            rid = self._rel(folder)
            record: Json = {}
            if kind == "grid":
                record = _read_json(os.path.join(folder, RECORD)) or {}
                states = {str(s.get("state"))
                          for s in self._record_shards(folder)}
                state = next((s for s in ("running", "failed", "stopped")
                              if s in states), "finished")
                name = record.get("experiment") or os.path.basename(folder)
            else:
                name, _ = self._meta(folder)
                state = "recorded"
            out.append({"projectRun": rid,
                        "id": self.opened.get(rid, "project:" + rid),
                        "label": "%s / %s" % (name or "experiment",
                                               os.path.basename(folder)),
                        "state": state, "rows": None, "live": True,
                        **self._recording_state(folder, record)})
        return out

    def _recording_state(self, folder: str, record: Json) -> Json:
        if record.get("recordingPolicy"):
            return infer_recording({}, record=record)
        copies = os.path.join(folder, "manifests") if record else folder
        names = [name for name in _listdir(copies)
                 if name.endswith((".yaml", ".yml"))]
        text = ""
        if names:
            with open(os.path.join(copies, sorted(names)[0]),
                      encoding="utf-8") as stream:
                text = stream.read()
        uel: Json = {"recording": {}}
        for key in ("record_execution", "record_model_outputs",
                    "recording.predictions", "recording.alignment",
                    "recording.trade_ledger", "recording.fold_details"):
            value = get_value(text, "uel." + key)
            if value is not None:
                if key.startswith("recording."):
                    uel["recording"][key.removeprefix("recording.")] = \
                        value.lower() == "true"
                else:
                    uel[key] = value.lower() == "true"
        metadata = _read_json(os.path.join(folder, "metadata.json"))
        if metadata is None and record:
            raw_shards = cast(list[Json], record.get("shards") or [])
            if raw_shards:
                metadata = _read_json(os.path.join(
                    folder, str(raw_shards[0].get("label")), "metadata.json"))
        inline_policy = get_value(text, "uel.recording") is not None
        if metadata is None and inline_policy:
            uel["recording"] = dict.fromkeys(uel["recording"] or (
                "predictions", "alignment", "trade_ledger", "fold_details"))
        manifest = (metadata or {}).get("yaml_reference") or {"uel": uel}
        recording = infer_recording(manifest, metadata, record,
                                    manifest_text=text)
        if metadata is None and inline_policy:
            recording["recordingReason"] = "Recorded inline policy needs " \
                "native metadata; its switches are unknown."
        return recording

    def inspect_admission(self, request_id: str, fingerprint: str
                          ) -> Json | None:
        """Find a durable admission before offering a replacement intent."""
        found: Json | None = None
        for folder, kind in self._run_folders(strict=True):
            if kind != "grid":
                continue
            with self.lock:
                with open(os.path.join(folder, RECORD),
                          encoding="utf-8") as stream:
                    raw: Any = json.load(stream)
            if not isinstance(raw, dict):
                raise ValueError("Grid run admission record must be an object")
            record = cast(Json, raw)
            raw_provenance: Any = record.get("provenance") or {}
            if not isinstance(raw_provenance, dict):
                raise ValueError("Grid run provenance must be an object")
            provenance = cast(Json, raw_provenance)
            if provenance.get("requestId") != request_id:
                continue
            if record.get("recordingMode") != "inspect" or found or \
                    provenance.get("requestFingerprint") != fingerprint:
                raise ValueError("Inspect admission identity is uncertain; "
                                 "inspect project status before retrying")
            found = {"run": self._rel(folder),
                     "name": record.get("experiment"),
                     "provenance": provenance}
        return found

    def runs(self, light: bool = False) -> list[Json]:
        """Every run, newest first: its experiment, when it started, its
        shards (rounds written of those planned, how each stands), and
        whether the sweep has it open."""
        out: list[Json] = []

        def count(path: str) -> int | None:
            path = results_path(os.path.dirname(path))
            if not light or rid in self.opened:
                return self._rows(path)
            seen = self.counts.get(path)
            return max(0, seen[3] - 1) if seen else None
        for folder, kind in self._run_folders():
            rid = self._rel(folder)
            stopping = False
            record: Json = {}
            recording: Json
            if kind == "grid":
                with self.lock:
                    record = _read_json(os.path.join(folder, RECORD)) or {}
                recording = self._recording_state(folder, record)
                shards: list[Json] = []
                raw: Any = record.get("shards")
                for s in cast(list[Any], raw) if isinstance(raw, list) else []:
                    if not isinstance(s, dict):
                        continue
                    sh = cast(Json, s)
                    label = str(sh.get("label"))
                    stopping = stopping or bool(sh.get("stopping"))
                    shards.append({
                        "label": label, "seed": sh.get("seed"),
                        "planned": sh.get("rounds"),
                        "rows": count(os.path.join(folder, label,
                                                   "results.csv")),
                        "state": sh.get("state"), "exit": sh.get("exit"),
                        "checkpoint": os.path.isfile(os.path.join(
                            folder, label, "checkpoint.json")),
                        "tail": sh.get("error") or _tail(os.path.join(
                            folder, "logs", label + ".log"))
                        if sh.get("state") == "failed" else None})
                started = record.get("started_at")
                name = str(record.get("experiment") or "")
            else:
                recording = self._recording_state(folder, {})
                name_got, planned = self._meta(folder)
                rows = count(os.path.join(folder, "results.csv"))
                shards = [{"label": os.path.basename(folder), "seed": None,
                           "planned": planned, "rows": rows,
                           "state": "finished" if planned is not None and
                           rows is not None and rows >= planned
                           else "incomplete", "exit": None,
                           "checkpoint": False, "tail": None}]
                try:
                    started = os.path.getmtime(os.path.join(folder,
                                                            "metadata.json"))
                except OSError:
                    continue    # removed while listed
                name = name_got or os.path.basename(folder)
            states = {str(s["state"]) for s in shards}
            state = next((x for x in ("running", "failed", "stopped",
                                      "incomplete") if x in states),
                         "finished")
            out.append({
                "id": rid, "kind": kind, "experiment": name,
                "started": started, "state": state, "shards": shards,
                "rows": sum(int(s["rows"]) for s in shards)
                if all(s["rows"] is not None for s in shards) else None,
                "planned": sum(int(s["planned"] or 0) for s in shards),
                "open": self.opened.get(rid), "note": self.notes.get(rid),
                "stopping": stopping, **recording,
                "provenance": record.get("provenance")
                if kind == "grid" else None})
        out.sort(key=lambda r: float(r["started"] or 0), reverse=True)
        return out

    def _record_shards(self, folder: str) -> list[Json]:
        with self.lock:
            record = _read_json(os.path.join(folder, RECORD)) or {}
        raw: Any = record.get("shards")
        return [cast(Json, s) for s in cast(list[Any], raw)
                if isinstance(s, dict)] if isinstance(raw, list) else []

    def state(self, light: bool = False) -> Json:
        runs = self.runs(light=light)
        return {"project": {"root": self.root,
                            "name": os.path.basename(self.root)},
                "limen": {"cli": self.cli, "version": self.version,
                          "capabilities": self.capabilities()},
                "cores": self.cores, "templates": self.templates,
                "experiments": self.experiments(runs), "runs": runs,
                "cohorts": self.cohorts()}

    # -- predictors -----------------------------------------------------------
    def activate(self, name: str) -> Json:

        '''
        Create the active selection for a finished predictor.

        Args:
            name (str): Finished predictor name

        Returns:
            Json: Selected series and predictor name
        '''

        if not NAME.fullmatch(name):
            raise ValueError('Invalid predictor name')
        folder = Path(self.root, COHORTS, name)
        with self.lock:
            spec = _read_json(str(folder / COHORT))
            if not spec or spec.get('state') != 'made' or not spec.get(
                    'cohort_id'):
                raise ValueError('Choose a finished predictor')
            series = series_for(folder, spec)
            selected = active(Path(self.root))
            selected[series] = name
            _write_json(str(Path(self.root) / ACTIVE), selected)
        return {'series': series, 'name': name}

    def cohorts(self) -> list[Json]:
        """The project's predictors, each cohorts/<name>/: its members, the
        result directory or directories they came from, how they were
        chosen, how its making stands (training with its progress, made
        with its cohort id, or failed with the end of its log)."""
        top = os.path.join(self.root, COHORTS)
        out: list[Json] = []
        try:
            selected = active(Path(self.root))
        except (OSError, ValueError):
            selected = None
        for name in sorted(_listdir(top)):
            folder = os.path.join(top, name)
            spec = _read_json(os.path.join(folder, COHORT))
            if spec is None:
                continue
            ids: Any = spec.get("permutation_ids")
            rounds: Any = spec.get("rounds")
            sources: Any = spec.get("sources")
            log = os.path.join(folder, "train.log")
            state = spec.get("state")
            entry: Json = {
                "name": name, "state": state,
                "members": len(cast(list[Any], rounds))
                if isinstance(rounds, list) else len(cast(list[Any], ids))
                if isinstance(ids, list) else 0,
                "source": spec.get("source"),
                # of several result directories: each, as its label orders
                "sources": [str(v) for _, v in sorted(
                    cast(dict[str, Any], sources).items())]
                if isinstance(sources, dict) else None,
                "cohortId": spec.get("cohort_id"),
                "startedAt": spec.get("started_at"),
                "madeAt": spec.get("made_at"), "chosen": spec.get("chosen"),
                "progress": None, "tail": None}
            if state == 'made':
                try:
                    if selected is None:
                        raise ValueError('Cannot read active-cohorts.json')
                    series = series_for(Path(folder), spec)
                    entry.update(series=series, active=selected.get(
                        series) == name)
                except ValueError as exc:
                    entry['servingReason'] = str(exc)
            if state == "training":
                entry["progress"] = _progress(log)
            elif state == "failed":
                entry["tail"] = _tail(log, 8)
            out.append(entry)
        return out

    def make_cohort(self, name: str, members: list[tuple[str, Json]],
                    chosen: Json) -> str:
        """A predictor of rounds of a run, ``members`` (each a result
        directory and its round's line): cohorts/<name>/ with
        ``cohort.json`` and, of one result directory, ``experiment/``, a
        slim result directory of their metadata, lines and rows; of
        several (a run's shards, each a manifest of its own),
        ``experiments/<label>/``, one for each. Then Limen's Trainer and
        Cohort in Limen's Python (grid/limen_cohort.py), watched until they
        end."""
        if not NAME.match(name):
            raise ValueError("a predictor's name is letters, digits, _ and "
                             "-, at most 64; got %r" % name)
        if self.python is None:
            raise ValueError("this server has no Python with Limen in it "
                             "(serve --limen-python)")
        keys = [(src, str(rec.get("round_id"))) for src, rec in members]
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("a predictor has members, each once")
        # the sources, in the order their first members come
        sources: dict[str, list[Json]] = {}
        for src, rec in members:
            sources.setdefault(src, []).append(rec)
        top = os.path.join(self.root, COHORTS)
        folder = os.path.join(top, name)
        os.makedirs(top, exist_ok=True)
        try:
            os.mkdir(folder)
        except FileExistsError as err:
            raise ValueError("%s exists already" % self._rel(folder)) from err

        def rel(src: str) -> str:
            return self._rel(src) if src.startswith(self.root) else src

        spec: Json = {"name": name, "state": "training",
                      "permutation_ids": [rid for _, rid in keys]}
        if len(sources) == 1:
            src = keys[0][0]
            _slim(src, os.path.join(folder, "experiment"), sources[src])
            spec["source"] = rel(src)
        else:
            labels: dict[str, str] = {}
            for src in sources:
                base = re.sub(r"[^A-Za-z0-9_.-]+", "_", os.path.basename(
                    os.path.normpath(src))).strip(".") or "source"
                label, k = base, 2
                while label in labels.values():
                    label, k = "%s-%d" % (base, k), k + 1
                labels[src] = label
                os.makedirs(os.path.join(folder, "experiments"),
                            exist_ok=True)
                _slim(src, os.path.join(folder, "experiments", label),
                      sources[src])
            spec["rounds"] = [[labels[src], rid] for src, rid in keys]
            spec["sources"] = {labels[src]: rel(src) for src in sources}
        spec.update(started_at=_now(), chosen=chosen)
        _write_json(os.path.join(folder, COHORT), spec)
        out: IO[bytes] = open(os.path.join(folder, "train.log"), "ab")
        try:
            proc = subprocess.Popen([self.python, WORKER, folder],
                                    cwd=self.root, stdout=out,
                                    stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL,
                                    start_new_session=True)
        except OSError as err:
            _write_json(os.path.join(folder, COHORT), {
                **spec, "state": "failed",
                "error": "the worker could not be started: %s" % err})
            raise ValueError("Limen's Python (%s) could not be started: %s"
                             % (self.python, err)) from err
        finally:
            out.close()

        def wait() -> None:
            code = proc.wait()
            with self.lock:
                record = _read_json(os.path.join(folder, COHORT))
                # a predictor whose record is gone (its folder being
                # removed) gets none written back
                if record is not None and (code != 0
                                           or record.get("state") != "made"):
                    record.update(state="failed", exit=code)
                    _write_json(os.path.join(folder, COHORT), record)
        watcher = threading.Thread(target=wait, daemon=True)
        self.watchers[name] = watcher
        watcher.start()
        return name

    # -- starting, stopping, resuming ----------------------------------------
    def _spawn(self, args: list[str], log: str,
               threads: int) -> subprocess.Popen[bytes]:
        env = dict(os.environ)
        for var in THREAD_VARS:
            env[var] = str(threads)
        env["TQDM_DISABLE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        out: IO[bytes] = open(log, "ab")
        try:
            return subprocess.Popen([self.cli, *args], cwd=self.root,
                                    stdout=out, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, env=env,
                                    start_new_session=True)
        finally:
            out.close()

    def start(self, name: str, rounds: object, shards: object,
              execution: object = None, outputs: object = None,
              version: object = None, recording_mode: object = None,
              provenance: object = None) -> str:
        """Run an experiment: its manifest copied once per shard with the
        shard's seed, its share of the rounds, its output path and the
        recording asked for, and ``limen run`` on each copy side by side.
        The shards share the rounds evenly (rounded up), so that their
        manifests differ only in the seed and the output path, as a run
        read from several directories must. Given the ``version`` of the
        manifest the page shows, it runs only that: a file changed since
        is refused. The run's id is its folder in the project."""
        path = self._manifest_path(name)
        if not os.path.isfile(path):
            raise ValueError("no experiment %s in manifests/" % name)
        if not isinstance(rounds, int) or isinstance(rounds, bool) or \
                not 1 <= rounds <= MAX_ROUNDS:
            raise ValueError("rounds is a whole number from 1 to %d"
                             % MAX_ROUNDS)
        if not isinstance(shards, int) or isinstance(shards, bool) or \
                not 1 <= shards <= self.cores:
            raise ValueError("shards is a whole number from 1 to %d, this "
                             "machine's cores" % self.cores)
        if shards > rounds:
            raise ValueError("%d shards cannot share %d rounds"
                             % (shards, rounds))
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if version is not None and _version_of(text) != version:
            raise ValueError("%s changed on disk since it was opened; open it "
                             "again before running it" % self._rel(path))
        source_text = text
        named_mode = recording_mode
        if named_mode is None and execution is None and outputs is None:
            named_mode = "sweep"
        if named_mode is not None:
            recording_policy = policy(named_mode)
            if not self.capabilities()["recordingModes"]:
                raise ValueError("Sweep and Inspect recording modes require "
                                 "Limen >= 5.30.2; this runtime is "
                                 + self.version)
            for key, value in (("record_execution", execution),
                               ("record_model_outputs", outputs)):
                if value is not None and value is not recording_policy[key]:
                    raise ValueError("recording mode %s conflicts with %s; "
                                     "omit legacy recording flags" % (
                                         named_mode, key))
            text = mark_manifest(set_values(text, manifest_values(named_mode)),
                                 named_mode)
        else:
            if any(value is not None and not isinstance(value, bool)
                   for value in (execution, outputs)):
                raise ValueError("execution and outputs must be booleans")
            if get_value(text, "uel.recording") is not None:
                raise ValueError("uel.recording is written inline; use a "
                                 "block mapping so Grid can preserve its "
                                 "policy without guessing recording switches")
            text = unmark_manifest(set_values(text, {
                "uel.record_execution": bool(execution),
                "uel.record_model_outputs": bool(outputs)}))
            if self.capabilities()["recordingPolicy"]:
                # Limen 5.31.2 omits every unset group; a legacy launch
                # keeps the complete recording it always had.
                text = set_values(text, {
                    "uel.recording." + key: True for key in GROUPS
                    if get_value(text, "uel.recording." + key) is None})
            text = re.sub(r"^# grid-launch-identity: .*\n?", "", text,
                          flags=re.M)
            recording_policy = infer_recording({}, record={
                "record": {"execution": bool(execution),
                           "outputs": bool(outputs)}})["recordingPolicy"]
            recording_policy["recording"] = {
                key: (get_value(text, "uel.recording." + key) or
                      "true").lower() == "true"
                for key in recording_policy["recording"]}
        if provenance is not None and not isinstance(provenance, dict):
            raise ValueError("provenance must be an object")
        # A JSON copy detaches immutable provenance from caller mutation.
        saved_provenance: Json | None = json.loads(json.dumps(
            provenance, allow_nan=False))
        text = re.sub(r"^# grid-inspect-provenance: .*\n?", "", text,
                      flags=re.M)
        if saved_provenance is not None:
            text = "# grid-inspect-provenance: " + json.dumps(
                saved_provenance, sort_keys=True, allow_nan=False,
                separators=(",", ":")) + "\n" + text
        problems = self.validate(text)
        if problems:
            raise ValueError("manifest preflight: %s: %s" % (
                problems[0]["path"], problems[0]["message"]))
        workers = manifest_workers(text)
        if shards * workers > self.cores:
            raise ValueError("shards * uel.workers exceeds the effective "
                             "CPU budget (%d); reduce shards or workers"
                             % self.cores)
        search = get_value(text, "uel.search_strategy.type")
        if named_mode is not None and search not in ("random", "grid"):
            raise ValueError("recording modes require an explicit native "
                             "random or grid search strategy")
        if shards > 1 and search != "random":
            raise ValueError("shards draw apart only in a random search "
                             "(uel.search_strategy.type: random); this "
                             "manifest's is %s" % (search or "not set"))
        seed_text = get_value(text, "uel.search_strategy.seed")
        try:
            seed = int(seed_text) if seed_text is not None else None
        except ValueError:
            seed = None
        if seed is None and (named_mode is not None or shards > 1):
            seed = random.randrange(1, 2 ** 31)
        if named_mode is not None and seed is not None:
            text = set_values(text, {"uel.search_strategy.seed": seed})
        source_seeds: Any = (saved_provenance or {}).get("sourceSeeds")
        if source_seeds is not None and (
                not isinstance(source_seeds, list) or
                len(cast(list[Any], source_seeds)) != shards or
                any(not isinstance(s, int) or isinstance(s, bool)
                    for s in cast(list[Any], source_seeds)) or
                len(set(cast(list[Any], source_seeds))) !=
                len(cast(list[Any], source_seeds))):
            raise ValueError("sourceSeeds must retain one distinct integer "
                             "seed per source shard")
        seeds_override = cast(list[int] | None, source_seeds)
        source_identity: Json = {
            "manifest": self._rel(path), "sha256": hashlib.sha256(
                source_text.encode("utf-8")).hexdigest()}
        runtime_identity: Json = {"verified": False,
                                  "limenVersion": self.version,
                                  "executable": os.path.realpath(self.cli),
                                  "python": self.python}
        if named_mode is not None:
            recorded_source, runtime_identity = launch_identity(
                text, self.root, self.cli, self.python, self.version)
            source_identity.update(recorded_source)
            source_identity["manifestSha256"] = source_identity["sha256"]
            data_identity = cast(Json, source_identity["data"])
            if data_identity.get("available") is True:
                text = set_values(text, {data_identity["manifestKey"]:
                                         data_identity["executionPath"]})
            # Exact native copies preserve this link through offline exports.
            text = re.sub(r"^# grid-launch-identity: .*\n?", "", text,
                          flags=re.M)
            text = "# grid-launch-identity: " + json.dumps({
                "sourceIdentity": source_identity,
                "runtimeIdentity": runtime_identity},
                separators=(",", ":"), sort_keys=True,
                allow_nan=False) + "\n" + text
        mode = get_value(text, "metadata.mode")
        base = "results" if mode == "production" else "results/dev"
        stamp = time.strftime("%Y%m%d_%H%M%S")
        parent = os.path.join(self.root, base, name)
        os.makedirs(parent, exist_ok=True)
        k = 1
        while True:
            # the folder is this run's once made: a start beside it takes
            # the next
            folder = os.path.join(parent, stamp if k == 1
                                  else "%s_%d" % (stamp, k))
            try:
                os.mkdir(folder)
                break
            except FileExistsError:
                k += 1
        rel_out = os.path.relpath(folder, os.path.join(self.root, base))
        os.makedirs(os.path.join(folder, "manifests"))
        os.makedirs(os.path.join(folder, "logs"))
        _write_text(os.path.join(folder, BASE_COPY), source_text)
        # Limen's native parallel workers each enforce one native thread.
        threads = 1 if workers > 1 else max(1, self.cores // shards)
        share = -(-rounds // shards)
        records: list[Json] = []
        for j in range(shards):
            label = "s%d" % (j + 1)
            shard_seed = seeds_override[j] if seeds_override is not None else \
                seed + j if shards > 1 and seed is not None else seed
            values: dict[str, object] = {
                "uel.n_permutations": share,
                "uel.output_path": "%s/%s" % (rel_out, label)}
            if shard_seed is not None:
                values["uel.search_strategy.seed"] = shard_seed
            _write_text(os.path.join(folder, "manifests", label + ".yaml"),
                        set_values(text, values))
            records.append({"label": label, "rounds": share,
                            "seed": shard_seed,
                            "pid": None, "state": "running", "exit": None,
                            "stopping": False})
        # the copies must pass too: the recording keys are Limen 5.16 and
        # 5.17's
        with open(os.path.join(folder, "manifests", "s1.yaml"),
                  encoding="utf-8") as f:
            problems = self.validate(f.read())
        if problems:
            raise ValueError("the run's copy of the manifest does not pass "
                             "limen validate: %s"
                             % problems[0]["message"].split("\n")[0])
        record: Json = {"experiment": name, "started_at": _now(),
                        "rounds": share * shards, "threads": threads,
                        "workers": workers,
                        "record": {
                            "execution": recording_policy["record_execution"],
                            "outputs": recording_policy[
                                "record_model_outputs"]},
                        "recordingMode": named_mode or "legacy",
                        "recordingPolicy": recording_policy,
                        "provenance": saved_provenance,
                        "sourceIdentity": source_identity,
                        "runtimeIdentity": runtime_identity,
                        "shards": records}
        rid = self._rel(folder)
        failed: str | None = None
        with self.lock:
            _write_json(os.path.join(folder, RECORD), record)
            for s in records:
                label = str(s["label"])
                if failed is None:
                    try:
                        proc = self._spawn(
                            ["run", "--no-progress-bar",
                             os.path.join(folder, "manifests",
                                          label + ".yaml")],
                            os.path.join(folder, "logs", label + ".log"),
                            threads)
                    except OSError as err:
                        failed = str(err)
                    else:
                        s["pid"] = proc.pid
                        self.procs[(rid, label)] = proc
                        continue
                # the shards started go on, watched; the rest are recorded
                # as failed, with why
                s.update(state="failed",
                         error="limen run could not be started: %s" % failed)
            _write_json(os.path.join(folder, RECORD), record)
        for s in records:
            if s["state"] == "running":
                self._watch(rid, folder, str(s["label"]))
        threading.Thread(target=self._open_when_written,
                         args=(rid, folder), daemon=True).start()
        if failed is not None:
            raise ValueError("limen run could not be started for %s: %s" % (
                _and([str(s["label"]) for s in records
                      if s["state"] == "failed"]), failed))
        return rid

    def _watch(self, rid: str, folder: str, label: str) -> None:
        proc = self.procs[(rid, label)]

        def wait() -> None:
            code = proc.wait()
            self._ended(folder, label, code)
        threading.Thread(target=wait, daemon=True).start()

    def _ended(self, folder: str, label: str, code: int | None) -> None:
        """A shard's process has ended: stopped when a stop was asked for;
        failed when it exited with an error; else (a clean exit, or one
        this server did not see) finished when its rounds are all written
        and stopped when not, as a SIGTERM from outside Grid stops it,
        with a checkpoint to resume from."""
        with self.lock:
            path = os.path.join(folder, RECORD)
            record = _read_json(path)
            if record is None:
                return
            for s in cast(list[Json], record.get("shards") or []):
                if s.get("label") != label:
                    continue
                if s.get("stopping"):
                    s["state"] = "stopped"
                elif code is None or code == 0:
                    done = self._rows(os.path.join(folder, label,
                                                   "results.csv"))
                    planned = s.get("rounds")
                    s["state"] = "finished" if isinstance(planned, int) and \
                        done >= planned else "stopped"
                else:
                    s["state"] = "failed"
                s["exit"] = code
                s["stopping"] = False
            _write_json(path, record)

    def _adopt(self) -> None:
        """Shards a previous server started and left running: still running
        when their process is (it is watched until it ends), else ended
        (how, by their rounds)."""
        for folder, kind in self._run_folders():
            if kind != "grid":
                continue
            for s in self._record_shards(folder):
                if s.get("state") != "running":
                    continue
                pid = s.get("pid")
                label = str(s.get("label"))
                if isinstance(pid, int) and _alive(pid, folder):
                    threading.Thread(target=self._poll_ended,
                                     args=(folder, label, pid),
                                     daemon=True).start()
                else:
                    self._ended(folder, label, None)

    def _poll_ended(self, folder: str, label: str, pid: int) -> None:
        while _alive(pid, folder):
            time.sleep(2.0)
        self._ended(folder, label, None)

    def _open_when_written(self, rid: str, folder: str) -> None:
        """Open a run Grid started in the sweep once each shard has written
        its first round (its results.csv and its round log), or has ended."""
        try:
            while True:
                shards = self._record_shards(folder)
                ready = all(
                    s.get("state") != "running" or (
                        os.path.isfile(os.path.join(
                            folder, str(s.get("label")), "results.csv"))
                        and os.path.isfile(round_path(os.path.join(
                            folder, str(s.get("label"))))))
                    for s in shards)
                if ready:
                    break
                time.sleep(1.0)
            self.open(rid)
        except ValueError as err:
            # said where the run is listed, not lost
            with self.open_lock:
                self.notes[rid] = str(err)

    def _planned(self, folder: str) -> int | None:
        """The rows a run Grid started plans: every shard's rounds, the
        shards read and those left out, so a run read without a shard that
        wrote nothing is not taken for done when the others are. None for
        a run made elsewhere (its manifest says)."""
        shards = self._record_shards(folder)
        rounds = [s.get("rounds") for s in shards]
        if not shards or not all(isinstance(r, int) and not isinstance(
                r, bool) and r > 0 for r in rounds):
            return None
        return sum(cast(list[int], rounds))

    def _readable(self, folder: str) -> tuple[list[str], list[str]]:
        """A run's result directories that can be read now, and its shards
        that ended without writing a round (read without them). Refused
        while a shard still running has written no round: a run Grid
        started then opens by itself once each has."""
        rid = self._rel(folder)
        if not os.path.isfile(os.path.join(folder, RECORD)):
            if not os.path.isfile(results_path(folder)):
                raise ValueError("%s has written no round yet" % rid)
            return [folder], []
        dirs: list[str] = []
        left: list[str] = []
        for s in self._record_shards(folder):
            label = str(s.get("label"))
            d = os.path.join(folder, label)
            if os.path.isfile(results_path(d)) and \
                    os.path.isfile(os.path.join(d, "metadata.json")) and \
                    os.path.isfile(round_path(d)):
                dirs.append(d)
            elif s.get("state") == "running":
                raise ValueError("%s is writing its first rounds; it opens "
                                 "by itself once each shard has written one"
                                 % rid)
            else:
                left.append(label)
        if not dirs:
            raise ValueError("%s ended without writing a round; its logs/ "
                             "say why" % rid)
        return dirs, left

    def open(self, rid: object) -> str:
        """The run in the sweep, opened once (a run being opened is not
        opened again meanwhile), without the shards that ended without
        writing a round; the sweep's id for it."""
        folder = self._folder(rid)
        key = self._rel(folder)
        with self.open_lock:
            if key in self.opened:
                return self.opened[key]
            if self.opener is None:
                raise ValueError("this server cannot open runs")
            dirs, left = self._readable(folder)
            sweep_id = self.opener(key, dirs, self._planned(folder))
            self.opened[key] = sweep_id
            if left:
                self.notes[key] = ("%s ended without writing a round, so the "
                                   "run is read without %s" % (
                                       _and(left),
                                       "it" if len(left) == 1 else "them"))
            else:
                self.notes.pop(key, None)
        return sweep_id

    def follow(self) -> None:
        """Follow active runs across shared services. Historical runs remain
        in the catalog and are read only when selected for analysis.
        A transient partially written directory is retried on the next scan.
        """
        def scan() -> None:
            while not self.discovery_stop.is_set():
                try:
                    runs = self.catalog()
                except (OSError, ValueError):
                    runs = []
                for run in runs:
                    rid = str(run["projectRun"])
                    if rid in self.opened or run["state"] != "running":
                        continue
                    try:
                        self.open(rid)
                    except (OSError, ValueError) as exc:
                        with self.open_lock:
                            self.notes[rid] = str(exc)
                self.discovery_stop.wait(1.0)
        threading.Thread(target=scan, daemon=True).start()

    def stop(self, rid: object) -> None:
        """Ask each running shard to stop as Limen stops: the round in hand
        finishes and a checkpoint is written. Asked again, the round in
        hand is cut short (Limen then checkpoints the last whole round)."""
        folder = self._folder(rid)
        with self.lock:
            path = os.path.join(folder, RECORD)
            record = _read_json(path)
            if record is None:
                raise ValueError("%s is not a run Grid started" % rid)
            asked = 0
            key = self._rel(folder)
            for s in cast(list[Json], record.get("shards") or []):
                pid = s.get("pid")
                if s.get("state") != "running" or not isinstance(pid, int):
                    continue
                proc = self.procs.get((key, str(s.get("label"))))
                if proc is not None:
                    # a process of this server's: signalled only while it
                    # has not ended
                    if proc.poll() is not None:
                        continue
                    proc.send_signal(signal.SIGTERM)
                else:
                    # one a previous server started: its id may have gone
                    # to another process since, so it must still be the
                    # shard's
                    if not _alive(pid, folder):
                        continue
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except ProcessLookupError:
                        continue
                asked += 1
                s["stopping"] = True
            _write_json(path, record)
        if not asked:
            raise ValueError("no shard of %s is running" % rid)

    def resume(self, rid: object) -> None:
        """Run on from each stopped or failed shard's checkpoint (``limen
        run --resume``), in the same folder and log."""
        folder = self._folder(rid)
        key = self._rel(folder)
        path = os.path.join(folder, RECORD)

        def checked_record() -> tuple[Json, int, int]:
            record = _read_json(path)
            if record is None:
                raise ValueError("%s is not a run Grid started" % rid)
            if record.get("recordingMode") == "sweep":
                raise ValueError("Sweep cannot resume: omitted recording "
                                 "evidence cannot be recovered; start a new "
                                 "linked Inspect run")
            recorded_policy = self._recording_state(folder, record)[
                "recordingPolicy"]["recording"]
            if any(enabled is not True
                   for enabled in recorded_policy.values()):
                raise ValueError("Cannot resume a lighter recording policy: "
                                 "complete recorded recovery evidence is "
                                 "required")
            with open(os.path.join(folder, BASE_COPY),
                      encoding="utf-8") as f:
                workers = manifest_workers(f.read())
            shard_count = len(record.get("shards") or [])
            if shard_count * workers > self.cores:
                raise ValueError("resume exceeds the effective CPU budget "
                                 "(%d); restore the run's CPU allocation"
                                 % self.cores)
            for shard in cast(list[Json], record.get("shards") or []):
                directory = os.path.join(folder, str(shard.get("label")))
                if shard.get("state") in ("stopped", "failed") and \
                        os.path.isfile(os.path.join(directory,
                                                    "checkpoint.json")):
                    check_resume_recording(directory)
            return record, workers, shard_count

        with self.lock:
            record, _, _ = checked_record()
        # Validate first; cold materialization runs outside the shared lock.
        for shard in cast(list[Json], record.get("shards") or []):
            directory = os.path.join(folder, str(shard.get("label")))
            if shard.get("state") in ("stopped", "failed") and \
                    descriptor(directory) is not None and os.path.isfile(
                        os.path.join(directory, "checkpoint.json")):
                materialize_in_place(directory)
        with self.lock:
            record, workers, shard_count = checked_record()
            threads = 1 if workers > 1 else max(1, self.cores // max(
                1, shard_count))
            record["threads"] = threads
            started: list[str] = []
            failed: str | None = None
            for s in cast(list[Json], record.get("shards") or []):
                label = str(s.get("label"))
                directory = os.path.join(folder, label)
                if s.get("state") not in ("stopped", "failed") or \
                        not os.path.isfile(os.path.join(directory,
                                                        "checkpoint.json")):
                    continue
                if failed is None:
                    try:
                        proc = self._spawn(
                            ["run", "--no-progress-bar", "--resume",
                             directory],
                            os.path.join(folder, "logs", label + ".log"),
                            threads)
                    except OSError as err:
                        failed = str(err)
                    else:
                        s.update(pid=proc.pid, state="running", exit=None,
                                 stopping=False, error=None)
                        self.procs[(key, label)] = proc
                        started.append(label)
                        continue
                s["error"] = ("limen run --resume could not be started: %s"
                              % failed)
            _write_json(path, record)
        for label in started:
            self._watch(key, folder, label)
        if started and key not in self.opened:
            threading.Thread(target=self._open_when_written,
                             args=(key, folder), daemon=True).start()
        if failed is not None:
            raise ValueError("limen run --resume could not be started: %s"
                             % failed)
        if not started:
            raise ValueError("no shard of %s has a checkpoint to resume from"
                             % rid)

    def diff(self, name: str, text: str) -> Json:
        """The experiment's manifest against the one its last run started
        from (a run Grid started keeps it as experiment.yaml; another
        keeps the copy ``limen run`` made)."""
        self._manifest_path(name)
        for r in self.runs():
            if r["experiment"] != name:
                continue
            folder = os.path.join(self.root, str(r["id"]))
            copy = os.path.join(folder, BASE_COPY)
            if r["kind"] != "grid":
                found = [n for n in os.listdir(folder)
                         if n.endswith((".yaml", ".yml"))]
                copy = os.path.join(folder, found[0]) if len(found) == 1 \
                    else ""
            if not copy or not os.path.isfile(copy):
                continue
            with open(copy, encoding="utf-8") as f:
                old = f.read()
            lines = list(difflib.unified_diff(
                old.splitlines(keepends=True), text.splitlines(keepends=True),
                fromfile="%s (as run)" % r["id"],
                tofile=self._rel(self._manifest_path(name)), n=2))
            return {"against": r["id"], "diff": "".join(lines)}
        return {"against": None, "diff": ""}
