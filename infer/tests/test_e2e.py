"""Installed bundles through the CLI and headless LSP.

A temporary STAVE_HOME and the test interpreter isolate installation from the user's runtime. Fixture paths
include spaces and non-ASCII characters to exercise the Go/Python boundary, and avoid the TF-excluded `testdata`.

Backend reference outputs are mapped to report diagnostics and coverage: reports omit scores for negative
predictions. The LSP checks require completion with the selected bundle's identity. The recorded outputs cover all
six classes, so they are compared under `--check-routing all`.
"""

import contextlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Any

import pytest
from support import FIXTURES, TOKENIZER_DIR, copy_fixture_package, go_stave

from stave_infer import toy

TOLERANCE = 1e-4
NO_SPAN = (-1, -1)
LSP_TIMEOUT = 180.0
RULE_CLASSES = ["P1", "P2", "P3"]
MODEL_CLASSES = ["TF", "DC", "RP"]
ROUTINGS: dict[str, tuple[str, ...]] = {
    "omitted": (),
    "split": ("--check-routing", "split"),
    "all": ("--check-routing", "all"),
}

Message = dict[str, Any]


def _stave(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(go_stave()), *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _ok(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 0, (result.args, result.stdout, result.stderr)
    return result.stdout


def _installed(tmp_path: Path, *variants: str) -> dict[str, str]:
    """Install the named toy bundles into a fresh STAVE_HOME and return its environment; the first is active."""
    env = {
        **os.environ,
        "STAVE_HOME": str(tmp_path / "home"),
        "STAVE_RUNTIME_PYTHON": sys.executable,
    }
    for variant in variants:
        bundle = tmp_path / f"toy-{variant}"
        toy.make_toy_bundle(variant, bundle, tokenizer_dir=TOKENIZER_DIR)
        _ok(_stave(env, "model", "add", str(bundle)))
    return env


def _report(env: dict[str, str], target: Path, *flags: str) -> dict[str, Any]:
    out = _ok(_stave(env, "check", "-json", *flags, str(target)))
    lines = out.splitlines()
    assert len(lines) == 1, out
    return json.loads(lines[0])


def _span(span: Any) -> tuple[int, int]:
    if span is None:
        return NO_SPAN
    if isinstance(span, dict):
        return (span["start"], span["end"])
    return (span[0], span[1])


def _compare(report: dict[str, Any], expected: dict[str, Any], pkg: Path) -> None:
    advisory = report["advisory"]
    assert advisory["status"] == "ok", advisory
    assert advisory["backend"]["id"] == expected["backend"]["id"]
    assert advisory["backend"]["detail"] == expected["backend"]["detail"]
    assert advisory["classes"] == expected["classes"]

    files = {f["name"]: f for f in report["files"]}
    assert sorted(files) == sorted(r["file"] for r in expected["files"])
    for name, f in files.items():
        assert f["path"] == str(pkg / name), "a request path did not round-trip"
        assert f["role"] in ("target", "test-target")

    advised = sorted(
        (p["file"], p["class"], _span(p["span"]), p["score"])
        for p in expected["predictions"]
        if p["coverage"] == "checked" and p["advice"]
    )
    reported = sorted(
        (name, d["class"], _span(d["span"]), d["score"])
        for name, f in files.items()
        for d in f["diagnostics"]
        if d["origin"] == "advisory"
    )
    assert [a[:3] for a in reported] == [a[:3] for a in advised]
    for got, want in zip(reported, advised, strict=True):
        assert abs(got[3] - want[3]) <= TOLERANCE, (got, want)
    for name, f in files.items():
        for d in f["diagnostics"]:
            if d["origin"] == "advisory":
                assert d["path"] == str(pkg / name)
                assert d["backend"]["id"] == expected["backend"]["id"]

    for record in expected["files"]:
        f = files[record["file"]]
        if "context" in record:
            assert report["context"]["digest"] == record["context"]
        for c in f["coverage"]:
            if c["origin"] != "advisory":
                continue
            assert record["status"] == "checked"
            if c["class"] not in record["classes"]:
                assert c["status"] == "unsupported", c
                assert "did not check this class" in c["reason"], c
                assert "candidates" not in c, c
                continue
            predictions = [
                p
                for p in expected["predictions"]
                if p["file"] == record["file"] and p["class"] == c["class"]
            ]
            withheld = record.get("withheld", {}).get(c["class"], {})
            items = sorted(
                [
                    (_span(p["span"]), p["coverage"], p["reason"])
                    for p in predictions
                    if p["coverage"] != "checked"
                ]
                + [
                    (NO_SPAN, "unsupported", reason)
                    for reason, count in withheld.items()
                    for _ in range(count)
                ]
            )
            got = sorted(
                (_span(i.get("span")), i["status"], i["reason"]) for i in c["items"]
            )
            assert got == items, (record["file"], c["class"])
            assert c["candidates"] == len(predictions) + sum(withheld.values())
            want_status = "checked"
            if items:
                statuses = {status for _, status, _ in items}
                want_status = "error" if "error" in statuses else "unsupported"
            assert c["status"] == want_status, (record["file"], c)


def test_installed_path_end_to_end(tmp_path: Path) -> None:
    env = {
        **os.environ,
        "STAVE_HOME": str(tmp_path / "home"),
        "STAVE_RUNTIME_PYTHON": sys.executable,
    }
    toy.make_toy_bundle("S", tmp_path / "toy-S", tokenizer_dir=TOKENIZER_DIR)
    archive = shutil.make_archive(
        str(tmp_path / "toy-S"), "zip", root_dir=tmp_path, base_dir="toy-S"
    )
    toy.make_toy_bundle("B", tmp_path / "toy-B", tokenizer_dir=TOKENIZER_DIR)
    pkg = copy_fixture_package(tmp_path / "stave é 😀 test")

    out = _ok(_stave(env, "model", "add", archive))
    assert "active model: toy-S" in out
    assert (tmp_path / "home" / "models" / "toy-S" / "manifest.json").is_file()

    report = _report(env, pkg, *ROUTINGS["all"])
    expected = json.loads((FIXTURES / "toy-expected" / "S.json").read_text())
    _compare(report, expected, pkg)

    _ok(_stave(env, "model", "add", str(tmp_path / "toy-B")))
    _ok(_stave(env, "model", "use", "toy-B"))
    switched = _report(env, pkg)
    assert switched["advisory"]["status"] == "ok", switched["advisory"]
    assert switched["advisory"]["backend"]["id"] == "toy-B"
    assert switched["advisory"]["backend"]["id"] != report["advisory"]["backend"]["id"]


def _slice(report: dict[str, Any], origin: str, classes: list[str]) -> dict[str, Any]:
    """Return each analysed file's diagnostics and coverage for one origin and the given classes."""
    return {
        f["name"]: (
            [
                d
                for d in f["diagnostics"]
                if d["origin"] == origin and d["class"] in classes
            ],
            [
                c
                for c in f["coverage"]
                if c["origin"] == origin and c["class"] in classes
            ],
        )
        for f in report["files"]
        if f["role"] in ("target", "test-target")
    }


@pytest.mark.parametrize("incomplete", [False, True])
def test_check_leaves_p1_p3_to_the_rules_unless_all_is_asked_for(
    tmp_path: Path, incomplete: bool
) -> None:
    env = _installed(tmp_path, "S")
    pkg = copy_fixture_package(tmp_path / "check")
    if incomplete:
        # A file that does not parse makes the package context incomplete, so the P2 rule cannot run.
        (pkg / "broken.go").write_text("package demo\n\nfunc {\n")
    omitted = _report(env, pkg)
    split = _report(env, pkg, *ROUTINGS["split"])
    everything = _report(env, pkg, *ROUTINGS["all"])

    assert omitted == split
    assert split["advisory"]["status"] == "ok"
    assert split["advisory"]["classes"] == MODEL_CLASSES
    assert everything["advisory"]["classes"] == RULE_CLASSES + MODEL_CLASSES

    # Rule-based results are the same in both modes.
    rules = _slice(split, "rule", RULE_CLASSES)
    assert rules == _slice(everything, "rule", RULE_CLASSES)
    found, coverage = rules["demo.go"]
    p2 = coverage[1]
    if incomplete:
        assert [d["class"] for d in found] == ["P1", "P3"]
        assert p2["class"] == "P2" and p2["status"] == "unsupported"
        assert p2["reason"].startswith("incomplete package context")
    else:
        assert [d["class"] for d in found] == ["P2", "P1", "P3"]
        assert [c["status"] for c in coverage] == ["checked"] * 3
    for name in ("demo_test.go", "external_test.go", "incomplete_test.go"):
        found, coverage = rules[name]
        assert found == [] and [c["status"] for c in coverage] == ["unsupported"] * 3

    # So are the model's results for TF, DC and RP.
    advised = _slice(split, "advisory", MODEL_CLASSES)
    assert advised == _slice(everything, "advisory", MODEL_CLASSES)
    assert [d["class"] for d in advised["demo.go"][0]] == ["RP"]
    assert [d["class"] for d in advised["demo_test.go"][0]] == ["TF"]

    # Only `all` asks the model about P1-P3.
    for found, coverage in _slice(split, "advisory", RULE_CLASSES).values():
        assert found == []
        assert [c["status"] for c in coverage] == ["unsupported"] * 3
        assert all("does not serve this class" in c["reason"] for c in coverage)
        assert all("candidates" not in c for c in coverage)
    found, coverage = _slice(everything, "advisory", RULE_CLASSES)["demo.go"]
    assert "P3" in [d["class"] for d in found]
    assert coverage[2]["class"] == "P3" and coverage[2]["candidates"] == 9
    if incomplete:
        # The model still reports its P2 candidate, which it cannot judge without the package context.
        p2 = coverage[1]
        assert p2["class"] == "P2" and p2["status"] == "unsupported"
        assert p2["candidates"] == 1
        assert [i["reason"] for i in p2["items"]] == ["ineligible: unknown_context"]


def _frame(message: Message) -> bytes:
    body = json.dumps({"jsonrpc": "2.0", **message}).encode()
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


def _read_frames(stream: IO[bytes], into: queue.Queue[Message | None]) -> None:
    """Put each framed message read from `stream` on the queue, then None when the stream ends."""
    while True:
        length = -1
        while line := stream.readline().rstrip(b"\r\n"):
            name, _, value = line.partition(b":")
            if name.strip().lower() == b"content-length":
                length = int(value)
        if length < 0:
            into.put(None)
            return
        into.put(json.loads(stream.read(length)))


def _await(
    messages: queue.Queue[Message | None],
    what: str,
    accept: Callable[[Message], bool],
    deadline: float,
) -> Message:
    """Return the first message accepted before the deadline. The others are dropped."""
    while True:
        try:
            message = messages.get(timeout=max(deadline - time.monotonic(), 0))
        except queue.Empty:
            raise AssertionError(f"no {what} within {LSP_TIMEOUT} s") from None
        assert message is not None, f"the server ended before {what}"
        if accept(message):
            return message


class _Session:
    """One initialized headless `stave lsp` session over stdio."""

    def __init__(self, stdin: IO[bytes], messages: queue.Queue[Message | None]) -> None:
        self._stdin, self._messages = stdin, messages

    def send(self, message: Message) -> None:
        self._stdin.write(_frame(message))
        self._stdin.flush()

    def answer(self, id: int, what: str) -> Message:
        deadline = time.monotonic() + LSP_TIMEOUT
        return _await(
            self._messages,
            what,
            lambda m: m.get("id") == id and "method" not in m,
            deadline,
        )

    def open(self, path: Path) -> None:
        self.send(
            {
                "method": "textDocument/didOpen",
                "params": {
                    "textDocument": {
                        "uri": path.as_uri(),
                        "languageId": "go",
                        "version": 1,
                        "text": path.read_bytes().decode("utf-8"),
                    }
                },
            }
        )

    def save(self, path: Path) -> None:
        self.send(
            {
                "method": "textDocument/didSave",
                "params": {"textDocument": {"uri": path.as_uri()}},
            }
        )

    def complete(self, path: Path, what: str) -> tuple[list[Message], Message]:
        """Return the diagnostics last published for `path` and the complete status that follows them."""
        uri, published = path.as_uri(), []

        def accept(m: Message) -> bool:
            params = m.get("params") or {}
            if params.get("uri") != uri:
                return False
            if m.get("method") == "textDocument/publishDiagnostics":
                published[:] = params["diagnostics"]
            if m.get("method") != "stave/status":
                return False
            assert params["state"] != "failed", params
            return params["state"] == "complete"

        deadline = time.monotonic() + LSP_TIMEOUT
        return published, _await(self._messages, what, accept, deadline)


@contextlib.contextmanager
def _lsp(env: dict[str, str], *flags: str) -> Iterator[_Session]:
    """Run `stave lsp FLAGS --stdio` from initialization to an orderly exit."""
    server = subprocess.Popen(
        [str(go_stave()), "lsp", *flags, "--stdio"],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert server.stdin is not None and server.stdout is not None
    stdin, stdout = server.stdin, server.stdout
    messages: queue.Queue[Message | None] = queue.Queue()
    threading.Thread(target=_read_frames, args=(stdout, messages), daemon=True).start()
    session = _Session(stdin, messages)
    try:
        session.send(
            {
                "id": 1,
                "method": "initialize",
                "params": {"processId": None, "rootUri": None, "capabilities": {}},
            }
        )
        session.answer(1, "initialize response")
        session.send({"method": "initialized", "params": {}})
        yield session
        session.send({"id": 2, "method": "shutdown", "params": None})
        session.answer(2, "shutdown response")
        session.send({"method": "exit", "params": None})
        assert server.wait(timeout=20) == 0
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()
        stdin.close()
        stdout.close()


def test_headless_lsp_session_names_each_toy_bundle(tmp_path: Path) -> None:
    env = _installed(tmp_path, "S", "B")
    demo = copy_fixture_package(tmp_path / "lsp") / "demo.go"

    def names(status: Message, backend: str) -> bool:
        detail = status["params"]["detail"]
        return any(line.startswith(f"backend {backend} (") for line in detail)

    with _lsp(env) as session:
        session.open(demo)
        session.save(demo)
        _, status = session.complete(demo, "complete status")
        assert names(status, "toy-S"), status["params"]

        _ok(_stave(env, "model", "use", "toy-B"))
        session.save(demo)
        _, status = session.complete(demo, "complete status after the switch")
        assert names(status, "toy-B"), status["params"]


def test_lsp_routes_checks_as_check_does(tmp_path: Path) -> None:
    env = _installed(tmp_path, "S")
    demo = copy_fixture_package(tmp_path / "lsp") / "demo.go"
    sessions = {}
    for mode, flags in ROUTINGS.items():
        with _lsp(env, *flags) as session:
            session.open(demo)
            diagnostics, status = session.complete(demo, f"complete status ({mode})")
        sessions[mode] = (diagnostics, status["params"])

    def finding(d: dict[str, Any]) -> tuple[Any, ...]:
        return (d["class"], d["origin"], _span(d["span"]), d["score"])

    assert sessions["omitted"] == sessions["split"]
    counted = {"split": ["DC", "RP"], "all": ["P1", "P2", "P3", "DC", "RP"]}
    for mode, classes in counted.items():
        diagnostics, status = sessions[mode]
        (target,) = (
            f
            for f in _report(env, demo, *ROUTINGS[mode])["files"]
            if f["name"] == demo.name
        )
        published = [finding(d["data"]) for d in diagnostics if "data" in d]
        assert published == [finding(d) for d in target["diagnostics"]]
        # The editor shows the message and the severity, so they must name the origin too.
        for d in diagnostics:
            if "data" not in d:
                continue  # a coverage note
            if d["data"]["origin"] == "rule":
                assert d["severity"] == 2 and d["message"].endswith(" (rule)"), d
            else:
                assert d["severity"] == 3 and " (advisory: toy-S, " in d["message"], d
        lines = [line for line in status["detail"] if " reported" in line]
        assert [line.partition(":")[0] for line in lines] == classes
    # Under `all` the model's findings for P1-P3 are among those checked above.
    advised = {
        d["data"]["class"]
        for d in sessions["all"][0]
        if "data" in d and d["data"]["origin"] == "advisory"
    }
    assert advised & set(RULE_CLASSES)


def test_an_incompatible_bundle_is_refused_with_the_runtimes_reason(
    tmp_path: Path,
) -> None:
    env = {
        **os.environ,
        "STAVE_HOME": str(tmp_path / "home"),
        "STAVE_RUNTIME_PYTHON": sys.executable,
    }
    bundle = tmp_path / "toy-S"
    toy.make_toy_bundle("S", bundle, tokenizer_dir=TOKENIZER_DIR)
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["seed"] = manifest["seed"] + 1
    (bundle / "manifest.json").write_text(json.dumps(manifest))

    result = _stave(env, "model", "add", str(bundle))
    assert result.returncode == 1
    assert "stave_infer:" in result.stderr and "seed" in result.stderr
    assert not (tmp_path / "home" / "models" / "toy-S").exists()
