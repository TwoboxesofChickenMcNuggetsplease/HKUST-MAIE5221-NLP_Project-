"""Retained demo storage/credentials can reopen one Run; no real Docker is used."""

import json
import os
import stat
from pathlib import Path

import pytest

from macp.runtime.evidence import CheckOrigin
from macp.workspace import __main__ as cli
from macp.workspace import fixture_host
from macp.workspace.service import read_member_tokens
from tests.macp.integration.test_fixture_host import BoundaryDouble

DEMO = ["demo", "--provider", "fake", "--fixture", "inclusive-sum"]


@pytest.fixture
def boundary(monkeypatch):
    runner = BoundaryDouble()
    opened = []

    def factory(database, execution, *, image):
        opened.append((database, execution, image))
        return fixture_host._FixtureWorkspaceService(
            database, execution, runner, CheckOrigin(backend="test_double")
        )

    monkeypatch.setattr(fixture_host, "open_fixture_service", factory)
    return runner, opened


def test_demo_without_retention_preserves_temporary_semantics_and_output(boundary, capsys):
    runner, opened = boundary
    assert cli.main(DEMO) == 1  # A test double cannot certify a Docker run.
    value = json.loads(capsys.readouterr().out)
    assert value["isolated_repair"] == "not_run" and "retained_state" not in value
    assert len(runner.calls) == 2 and len(opened) == 1
    assert not opened[0][0].parent.exists()


def test_retained_run_reopens_through_serve_without_execution(tmp_path, monkeypatch, boundary, capsys):
    from macp.workspace import service as service_module

    runner, opened = boundary
    target = tmp_path / "retained"
    assert cli.main([*DEMO, "--retain-state", str(target)]) == 1
    demo_output = capsys.readouterr()
    summary = json.loads(demo_output.out)
    assert summary["retained_state"] == str(target) and summary["isolated_repair"] == "not_run"
    db, scratch, token_file = target / "workspace.sqlite3", target / "scratch", target / "control" / "member-tokens.json"
    assert db.is_file() and db.with_name(db.name + ".fixture-data").is_dir() and scratch.is_dir()
    # POSIX ownership/mode or the protected Windows user/SYSTEM DACL is
    # validated on the open handle by this same API used by authenticated serve.
    saved = read_member_tokens(token_file)
    assert len(saved["tokens"]) == 2
    if os.name != "nt":
        assert not (stat.S_IMODE(target.stat().st_mode) & 0o077)
        assert not (stat.S_IMODE(token_file.stat().st_mode) & 0o077)
    for token in saved["tokens"].values():
        assert token not in demo_output.out + demo_output.err
    assert len(runner.calls) == 2
    captured = []

    class ReadOnlyServer:
        origin = "http://127.0.0.1:0"

        def __init__(self, address, service):
            assert address == ("127.0.0.1", 0)
            assert not service.setup.tokens  # The existing members were not reprovisioned.
            self.service = service

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def serve_forever(self, **_):
            token = next(iter(saved["tokens"].values()))
            view = self.service.request(token, "GET", "/v1/evidence?work_item_id=" + summary["work_item_id"])["data"]
            captured.extend(view["coding_stages"])
            assert self.service.bridge.controller.max_observed_model_concurrency == 0

    monkeypatch.setattr(service_module, "WorkspaceHTTPServer", ReadOnlyServer)
    assert cli.main(["serve", "--fixture", "inclusive-sum", "--database", str(db), "--execution-root", str(scratch),
                     "--token-file", str(token_file), "--port", "0"]) == 0
    assert captured == summary["coding_stages"] and len(captured) == 1
    assert captured[0]["stage"]["run_id"] == summary["claim"]["binding"]["run_id"]
    assert len(runner.calls) == 2 and opened[0] == opened[1]
    serve_output = capsys.readouterr()
    assert all(token not in serve_output.out + serve_output.err for token in saved["tokens"].values())


def test_retain_state_is_fixture_only_and_requires_new_trusted_local_dir(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fixture_host, "open_fixture_service", lambda *_a, **_kw: pytest.fail("Must reject before opening a host."))
    target = tmp_path / "old"
    target.mkdir()
    with pytest.raises(SystemExit) as invalid_option:
        cli.main(["demo", "--retain-state", str(tmp_path / "new")])
    assert invalid_option.value.code == 2 and not (tmp_path / "new").exists()
    for name in (str(target), str(tmp_path / "no-parent" / "new"), str(target / ".." / "new"),
                 "//invalid-host/share/state", "https://invalid.invalid/state", str(tmp_path / "name:stream")):
        with pytest.raises(SystemExit) as invalid_path:
            cli.main([*DEMO, "--retain-state", name])
        assert invalid_path.value.code == 1
    assert target.is_dir() and not list(target.iterdir())
    monkeypatch.setattr(cli, "_local_parent", lambda _: False)
    with pytest.raises(SystemExit):
        cli.main([*DEMO, "--retain-state", str(tmp_path / "network-mounted")])
    assert not (tmp_path / "network-mounted").exists()
    assert "retained_state" not in capsys.readouterr().out


def test_missing_docker_creates_no_state_and_does_not_delete_existing_content(tmp_path, monkeypatch, capsys):
    target = tmp_path / "new-at-first"

    def unavailable(*_, **__):
        raise fixture_host.FixtureUnavailable("local_docker_engine_unavailable")

    monkeypatch.setattr(fixture_host, "open_fixture_service", unavailable)
    with pytest.raises(SystemExit) as skipped:
        cli.main([*DEMO, "--retain-state", str(target)])
    assert skipped.value.code == 1 and not target.exists() and not list(tmp_path.iterdir())
    streams = capsys.readouterr()
    assert "Fixture NOT RUN" in streams.err and not streams.out

    def raced(database: Path, *_a, **_kw):
        (database.parent / "other-owner-content").touch()
        raise fixture_host.FixtureUnavailable("local_docker_engine_unavailable")

    monkeypatch.setattr(fixture_host, "open_fixture_service", raced)
    with pytest.raises(SystemExit):
        cli.main([*DEMO, "--retain-state", str(target)])
    assert [o.name for o in target.iterdir()] == ["other-owner-content"]
