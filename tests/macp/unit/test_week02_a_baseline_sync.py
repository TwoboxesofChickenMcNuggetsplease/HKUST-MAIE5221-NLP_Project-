"""Keep both pinned A synchronizations distinct from arbitrary later drift."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "week02_a_baseline_sync", ROOT / "scripts/check_week02_a_baseline.py"
)
assert SPEC is not None and SPEC.loader is not None
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)
pytestmark = pytest.mark.usefixtures("week02_no_network")

CHANGED = tuple(f"changed-{number}.txt" for number in range(6))
INTRODUCED = tuple(f"introduced-{number}.txt" for number in range(3))
UNCHANGED = ("untouched.txt", ".gitattributes")
ALL_FILES = (*CHANGED, *UNCHANGED, *INTRODUCED)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(root: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    return subprocess.run(
        [
            "git", "-c", "user.name=Baseline Test",
            "-c", "user.email=baseline@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args,
        ],
        cwd=root, check=True, capture_output=True, input=input_bytes, timeout=30,
    ).stdout


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")


@pytest.fixture(scope="module")
def repository_template(tmp_path_factory):
    """Construct one local repository; individual tests receive isolated copies."""
    root = tmp_path_factory.mktemp("a-baseline-template")
    git(root, "init")
    original = {name: f"Original {name}.\r\n".encode() for name in (*CHANGED, "untouched.txt")}
    original[".gitattributes"] = b"* text eol=lf\n"
    for name, data in original.items():
        (root / name).write_bytes(data)
    git(root, "add", "--", *original)
    git(root, "commit", "-m", "test: original baseline")
    baseline_commit = git(root, "rev-parse", "HEAD").decode().strip()
    files = {name: digest(data) for name, data in original.items()}
    manifest = {
        "schema_version": "member-a-baseline/1",
        "baseline_commit": baseline_commit,
        "existing_file_count": len(files),
        "entry_files_sha256": CHECKER.content_digest(files),
        "files": files,
    }
    manifest_path = root / CHECKER.MANIFEST_RELATIVE
    write_json(manifest_path, manifest)
    for name in (*CHANGED, *INTRODUCED):
        (root / name).write_bytes(f"Authorized sync {name}.\n".encode())
    git(root, "add", "--", *CHANGED, *INTRODUCED)
    git(root, "commit", "-m", "test: authorized synchronization")
    sync_commit = git(root, "rev-parse", "HEAD").decode().strip()
    before, after = CHECKER._tree(root, baseline_commit), CHECKER._tree(root, sync_commit)
    record = {
        "schema_version": "member-a-develop-sync/1",
        "baseline_manifest_sha256": digest(manifest_path.read_bytes()),
        "baseline_commit": baseline_commit,
        "integrated_develop_commit": sync_commit,
        "baseline_tree": git(root, "rev-parse", f"{baseline_commit}^{{tree}}").decode().strip(),
        "integrated_develop_tree": git(root, "rev-parse", f"{sync_commit}^{{tree}}").decode().strip(),
        "original_file_count": len(original),
        "changed_original_file_count": len(CHANGED),
        "introduced_file_count": len(INTRODUCED),
        "changed_files": {},
        "introduced_files": {},
    }
    for name in (*CHANGED, *INTRODUCED):
        fields = {
            "mode": after[name][0], "after_blob": after[name][1],
            "after_sha256": digest((root / name).read_bytes()),
        }
        if name in CHANGED:
            fields.update({"before_blob": before[name][1], "before_sha256": files[name]})
        record["changed_files" if name in CHANGED else "introduced_files"][name] = fields
    write_json(root / CHECKER.SYNC_RELATIVE, record)
    return root, original, manifest, record


@pytest.fixture
def synced_tree(tmp_path, monkeypatch, repository_template):
    template, original, _manifest, record = repository_template
    root = tmp_path / "repository"
    shutil.copytree(template, root)
    for field, value in {
        "BASELINE_COMMIT": record["baseline_commit"],
        "SYNC_COMMIT": record["integrated_develop_commit"],
        "BASELINE_MANIFEST_SHA256": record["baseline_manifest_sha256"],
        "ORIGINAL_FILE_COUNT": len(original),
    }.items():
        monkeypatch.setattr(CHECKER, field, value)
    return root, root / CHECKER.MANIFEST_RELATIVE, root / CHECKER.SYNC_RELATIVE, original


def test_production_authorization_is_exact_and_historical_manifest_is_unchanged():
    manifest_bytes = (ROOT / CHECKER.MANIFEST_RELATIVE).read_bytes()
    record = json.loads((ROOT / CHECKER.SYNC_RELATIVE).read_text(encoding="utf-8"))
    assert digest(manifest_bytes) == CHECKER.BASELINE_MANIFEST_SHA256
    assert CHECKER.BASELINE_COMMIT == "a6f926f2cf0345b7c995e12127112df359385e81"
    assert CHECKER.SYNC_COMMIT == "d5a4bfdecc157647a81b85f473c7e6da80c970e9"
    assert record["original_file_count"] == CHECKER.ORIGINAL_FILE_COUNT == 537
    assert len(record["changed_files"]) == CHECKER.CHANGED_FILE_COUNT == 6
    assert len(record["introduced_files"]) == CHECKER.INTRODUCED_FILE_COUNT == 3
    assert set(record["changed_files"]) == {
        "docs/acceptance/sandbox_threat_model.md", "docs/acceptance/tool_layer_interfaces.md",
        "docs/acceptance/week-01-member-c.md", "src/macp/tools/broker.py",
        "src/macp/tools/registry.py", "src/macp/tools/result.py",
    }
    assert set(record["introduced_files"]) == {
        "tests/macp/unit/test_final_authority.py", "tests/macp/unit/test_pr11_followup.py",
        "tests/macp/unit/test_truncation_evidence.py",
    }


def test_strict_and_synchronized_modes_remain_distinct_and_read_only(synced_tree):
    root, manifest, sync, original = synced_tree
    manifest_bytes = manifest.read_bytes()
    index_bytes = (root / ".git/index").read_bytes()
    count, errors = CHECKER.verify(root, manifest)
    assert count == len(original)
    assert set(errors) == {f"Changed baseline file: {name}" for name in CHANGED}
    assert CHECKER.verify(root, manifest, sync) == (len(original), [])
    assert manifest.read_bytes() == manifest_bytes
    assert (root / ".git/index").read_bytes() == index_bytes


def test_old_strict_success_keeps_raw_crlf_even_when_git_stores_lf(synced_tree):
    root, manifest, _, original = synced_tree
    for name, data in original.items():
        (root / name).write_bytes(data)
    assert git(root, "show", f"{CHECKER.BASELINE_COMMIT}:untouched.txt").endswith(b".\n")
    assert (root / "untouched.txt").read_bytes().endswith(b".\r\n")
    assert CHECKER.verify(root, manifest) == (len(original), [])


@pytest.mark.parametrize("name", ALL_FILES)
@pytest.mark.parametrize("change", ["modify", "delete"])
def test_every_original_and_sync_introduced_file_is_mandatory(synced_tree, name, change):
    root, manifest, sync, _ = synced_tree
    if change == "modify":
        (root / name).write_bytes(b"Unapproved working content.\n")
    else:
        (root / name).unlink()
    _, errors = CHECKER.verify(root, manifest, sync)
    assert len(errors) == 1 and name in errors[0]


@pytest.mark.parametrize("name", [CHANGED[0], INTRODUCED[0], "untouched.txt"])
def test_no_newline_normalization_can_hide_raw_byte_drift(synced_tree, name):
    root, manifest, sync, _ = synced_tree
    path = root / name
    old = path.read_bytes()
    path.write_bytes(old.replace(b"\r\n", b"\n") if b"\r\n" in old else old.replace(b"\n", b"\r\n"))
    assert CHECKER.verify(root, manifest, sync)[1]


@pytest.mark.parametrize("field", [
    "baseline_commit", "integrated_develop_commit", "baseline_manifest_sha256",
    "schema_version", "original_file_count", "changed_original_file_count", "introduced_file_count",
])
def test_record_cannot_replace_pinned_authorization(synced_tree, field):
    root, manifest, sync, _ = synced_tree
    record = json.loads(sync.read_text(encoding="utf-8"))
    record[field] = "0" * 40 if isinstance(record[field], str) else record[field] + 1
    write_json(sync, record)
    with pytest.raises(ValueError, match="pinned authorization"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("field", ["baseline_tree", "integrated_develop_tree"])
def test_record_must_match_immutable_commit_tree(synced_tree, field):
    root, manifest, sync, _ = synced_tree
    record = json.loads(sync.read_text(encoding="utf-8"))
    record[field] = "0" * 40
    write_json(sync, record)
    with pytest.raises(ValueError, match="pinned Git tree"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("field", ["before_blob", "before_sha256", "after_blob", "after_sha256", "mode"])
def test_record_cannot_forge_per_file_git_or_raw_evidence(synced_tree, field):
    root, manifest, sync, _ = synced_tree
    record = json.loads(sync.read_text(encoding="utf-8"))
    record["changed_files"][CHANGED[0]][field] = "forged"
    write_json(sync, record)
    with pytest.raises(ValueError, match="pinned Git evidence"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("mutation", ["omit_changed", "omit_introduced", "exempt_other", "move_introduced"])
def test_record_cannot_omit_or_expand_the_exact_git_delta(synced_tree, mutation):
    root, manifest, sync, _ = synced_tree
    record = json.loads(sync.read_text(encoding="utf-8"))
    if mutation == "omit_changed":
        del record["changed_files"][CHANGED[0]]
    elif mutation == "omit_introduced":
        del record["introduced_files"][INTRODUCED[0]]
    elif mutation == "exempt_other":
        record["changed_files"]["untouched.txt"] = record["changed_files"][CHANGED[0]]
    else:
        record["changed_files"][INTRODUCED[0]] = record["introduced_files"].pop(INTRODUCED[0])
    write_json(sync, record)
    with pytest.raises(ValueError, match="exact pinned Git delta"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("name", [CHANGED[0], INTRODUCED[0]])
def test_updating_record_hash_cannot_legitimize_a_later_working_edit(synced_tree, name):
    root, manifest, sync, _ = synced_tree
    (root / name).write_bytes(b"Forged authorized after content.\n")
    record = json.loads(sync.read_text(encoding="utf-8"))
    field = "changed_files" if name in CHANGED else "introduced_files"
    record[field][name]["after_sha256"] = digest((root / name).read_bytes())
    write_json(sync, record)
    with pytest.raises(ValueError, match="pinned Git evidence"):
        CHECKER.verify(root, manifest, sync)


def test_sync_cannot_rewrite_even_manifest_whitespace(synced_tree):
    root, manifest, sync, _ = synced_tree
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="baseline manifest changed"):
        CHECKER.verify(root, manifest, sync)


def test_sync_requires_authorized_commit_in_current_history(synced_tree):
    root, manifest, sync, _ = synced_tree
    git(root, "update-ref", "HEAD", CHECKER.BASELINE_COMMIT)
    with pytest.raises(ValueError, match="HEAD does not contain"):
        CHECKER.verify(root, manifest, sync)


def test_later_additive_commit_is_not_a_new_blanket_baseline(synced_tree):
    root, manifest, sync, original = synced_tree
    (root / "new-a-file.txt").write_bytes(b"Additive A delivery.\n")
    git(root, "add", "new-a-file.txt")
    git(root, "commit", "-m", "test: later additive work")
    assert CHECKER.verify(root, manifest, sync) == (len(original), [])
    (root / CHANGED[0]).write_bytes(b"Unauthorized later commit.\n")
    git(root, "add", CHANGED[0])
    git(root, "commit", "-m", "test: later existing-file drift")
    assert CHECKER.verify(root, manifest, sync)[1] == [f"Changed baseline file: {CHANGED[0]}"]


def test_local_replace_refs_cannot_rewrite_the_pinned_objects(synced_tree):
    root, manifest, sync, original = synced_tree
    git(root, "replace", CHECKER.SYNC_COMMIT, CHECKER.BASELINE_COMMIT)
    assert CHECKER.verify(root, manifest, sync) == (len(original), [])


def test_missing_pinned_object_fails_closed(synced_tree):
    root, manifest, sync, _ = synced_tree
    oid = CHECKER.SYNC_COMMIT
    object_path = root / ".git/objects" / oid[:2] / oid[2:]
    object_path.chmod(stat.S_IWRITE | stat.S_IREAD)
    object_path.unlink()
    with pytest.raises(ValueError, match="pinned Git object is missing"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("output", [b"", b"0 blob 5\nshort", b"0 missing\n"])
def test_malformed_object_batches_are_not_evidence(tmp_path, monkeypatch, output):
    monkeypatch.setattr(CHECKER, "_git", lambda *args, **kwargs: output)
    with pytest.raises(ValueError):
        CHECKER._objects(tmp_path, {"0" * 40: "blob"})


@pytest.mark.parametrize("tail", [b"tampered\n", b"short", b"tampered\nextra"])
def test_object_size_hash_and_trailing_data_are_checked(tmp_path, monkeypatch, tail):
    oid = hashlib.sha1(b"blob 8\0original").hexdigest()
    output = f"{oid} blob 8\n".encode() + tail
    monkeypatch.setattr(CHECKER, "_git", lambda *args, **kwargs: output)
    with pytest.raises(ValueError):
        CHECKER._objects(tmp_path, {oid: "blob"})


def run_main(root, monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["check_week02_a_baseline.py", "--root", str(root), *args])
    return CHECKER.main()


@pytest.mark.parametrize("arguments", [(), ("--sync-record", str(CHECKER.SYNC_RELATIVE))])
def test_default_and_explicit_sync_report_unchanged_separately(synced_tree, monkeypatch, capsys, arguments):
    root, _, _, _ = synced_tree
    assert run_main(root, monkeypatch, *arguments) == 0
    output = capsys.readouterr().out
    assert "8 original files: 2 unchanged; 6 exactly synchronized" in output
    assert "Verified all 3 files introduced" in output
    assert "Existing code, tests, fixtures, plans" not in output


def test_strict_cli_rejects_sync_without_claiming_unchanged(synced_tree, monkeypatch, capsys):
    root, _, _, _ = synced_tree
    assert run_main(root, monkeypatch, "--strict") == 1
    output = capsys.readouterr().out
    assert output.count("Changed baseline file:") == 6
    assert "are unchanged" not in output


def test_default_uses_strict_on_original_history(synced_tree, monkeypatch, capsys):
    root, _, _, original = synced_tree
    git(root, "update-ref", "HEAD", CHECKER.BASELINE_COMMIT)
    for name, data in original.items():
        (root / name).write_bytes(data)
    assert run_main(root, monkeypatch) == 0
    output = capsys.readouterr().out
    assert "Verified 8 original files against the recorded Member A entry snapshot." in output
    assert "Existing code, tests, fixtures, plans, acceptance records, and dependencies are unchanged." in output


def test_default_cannot_silently_skip_a_missing_sync_record(synced_tree, monkeypatch, capsys):
    root, _, sync, _ = synced_tree
    sync.unlink()
    assert run_main(root, monkeypatch) == 1
    assert "cannot be verified" in capsys.readouterr().out


def test_default_cannot_downgrade_when_pinned_objects_are_missing(synced_tree, monkeypatch, capsys):
    root, _, _, original = synced_tree
    oid = CHECKER.SYNC_COMMIT
    object_path = root / ".git/objects" / oid[:2] / oid[2:]
    object_path.chmod(stat.S_IWRITE | stat.S_IREAD)
    object_path.unlink()
    for name, data in original.items():
        (root / name).write_bytes(data)
    assert run_main(root, monkeypatch) == 1
    assert "cannot be verified" in capsys.readouterr().out


def test_one_verification_batches_objects_and_never_writes_git(synced_tree, monkeypatch):
    root, manifest, sync, _ = synced_tree
    original_git = CHECKER._git
    commands = []

    def capture(root, *args, **kwargs):
        commands.append(args)
        return original_git(root, *args, **kwargs)

    monkeypatch.setattr(CHECKER, "_git", capture)
    assert not CHECKER.verify(root, manifest, sync)[1]
    assert len(commands) == 7
    assert sum(args[:2] == ("cat-file", "--batch") for args in commands) == 2
    assert {args[0] for args in commands} == {"ls-tree", "cat-file", "merge-base"}


SECOND_CHANGED = (*CHANGED[:5], "untouched.txt", INTRODUCED[0])
SECOND_INTRODUCED = ("sandbox/Dockerfile", *(f"second-added-{number}.txt" for number in range(11)))
SECOND_ORIGINAL_CHANGED = (*CHANGED, "untouched.txt")


@pytest.fixture(scope="module")
def second_repository_template(tmp_path_factory, repository_template):
    """Add a source develop and equal-tree merge without touching the first fixture."""
    template, original, manifest, first = repository_template
    root = tmp_path_factory.mktemp("a-second-baseline-template") / "repository"
    shutil.copytree(template, root)
    for name in (*SECOND_CHANGED, *SECOND_INTRODUCED):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"Second synchronization {name}.\nPinned complete contents.\n".encode())
    git(root, "add", "--", *SECOND_CHANGED, *SECOND_INTRODUCED)
    git(root, "commit", "-m", "test: source develop")
    source = git(root, "rev-parse", "HEAD").decode().strip()
    tree = git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    merged = git(
        root, "commit-tree", tree, "-p", first["integrated_develop_commit"], "-p", source,
        "-m", "test: merged source develop without content drift",
    ).decode().strip()
    git(root, "update-ref", "HEAD", merged)
    before = CHECKER._tree(root, first["integrated_develop_commit"])
    after = CHECKER._tree(root, merged)
    previous = {
        **manifest["files"],
        **{name: value["after_sha256"] for name, value in first["changed_files"].items()},
        **{name: value["after_sha256"] for name, value in first["introduced_files"].items()},
    }
    record = {
        "schema_version": "member-a-develop-sync/2",
        "baseline_manifest_sha256": first["baseline_manifest_sha256"],
        "previous_sync_record_sha256": digest((root / CHECKER.SYNC_RELATIVE).read_bytes()),
        "baseline_commit": first["baseline_commit"],
        "previous_integrated_develop_commit": first["integrated_develop_commit"],
        "integrated_develop_commit": merged,
        "source_develop_commit": source,
        "previous_integrated_develop_tree": first["integrated_develop_tree"],
        "integrated_develop_tree": tree,
        "source_develop_tree": tree,
        "original_file_count": len(original),
        "changed_original_file_count": len(SECOND_ORIGINAL_CHANGED),
        "range_changed_file_count": len(SECOND_CHANGED),
        "range_introduced_file_count": len(SECOND_INTRODUCED),
        "introduced_file_count": len(INTRODUCED) + len(SECOND_INTRODUCED),
        "changed_files": {},
        "introduced_files": {},
    }
    for name in (*SECOND_CHANGED, *SECOND_INTRODUCED):
        data = (root / name).read_bytes()
        fields = {
            "mode": after[name][0], "after_blob": after[name][1],
            "after_sha256": digest(data), "checkout_transform": "identity",
        }
        if name in SECOND_CHANGED:
            fields.update(before_blob=before[name][1], before_sha256=previous[name])
        if name == "sandbox/Dockerfile":
            fields.update({
                "checkout_transform": "identity-or-lf-to-crlf",
                "checkout_crlf_sha256": digest(data.replace(b"\n", b"\r\n")),
            })
        record["changed_files" if name in SECOND_CHANGED else "introduced_files"][name] = fields
    write_json(root / CHECKER.SECOND_SYNC_RELATIVE, record)
    return root, original, record


@pytest.fixture
def second_synced_tree(tmp_path, monkeypatch, second_repository_template):
    template, original, record = second_repository_template
    root = tmp_path / "repository"
    shutil.copytree(template, root)
    for field, value in {
        "BASELINE_COMMIT": record["baseline_commit"],
        "SYNC_COMMIT": record["previous_integrated_develop_commit"],
        "SECOND_SYNC_COMMIT": record["integrated_develop_commit"],
        "SECOND_SYNC_SOURCE_COMMIT": record["source_develop_commit"],
        "BASELINE_MANIFEST_SHA256": record["baseline_manifest_sha256"],
        "FIRST_SYNC_RECORD_SHA256": record["previous_sync_record_sha256"],
        "ORIGINAL_FILE_COUNT": len(original),
        "SECOND_SYNC_CHANGED_ORIGINAL_COUNT": len(SECOND_ORIGINAL_CHANGED),
    }.items():
        monkeypatch.setattr(CHECKER, field, value)
    return root, root / CHECKER.MANIFEST_RELATIVE, root / CHECKER.SECOND_SYNC_RELATIVE, original


def test_second_production_authorization_pins_each_range_and_both_historical_records():
    first_bytes = (ROOT / CHECKER.SYNC_RELATIVE).read_bytes()
    first = json.loads(first_bytes)
    second = json.loads((ROOT / CHECKER.SECOND_SYNC_RELATIVE).read_text(encoding="utf-8"))
    assert digest(first_bytes) == CHECKER.FIRST_SYNC_RECORD_SHA256
    assert second["previous_sync_record_sha256"] == CHECKER.FIRST_SYNC_RECORD_SHA256
    assert second["baseline_manifest_sha256"] == digest((ROOT / CHECKER.MANIFEST_RELATIVE).read_bytes())
    assert second["previous_integrated_develop_commit"] == CHECKER.SYNC_COMMIT
    assert second["integrated_develop_commit"] == CHECKER.SECOND_SYNC_COMMIT == "8c7ca1b9bb06f368325a9707b24f8d1732dfb602"
    assert second["source_develop_commit"] == CHECKER.SECOND_SYNC_SOURCE_COMMIT == "44675099b590cfbda73129a062c05a8507415cad"
    assert second["integrated_develop_tree"] == second["source_develop_tree"] == "272a4e29186e44507ff7830089977015e0384c6b"
    assert second["original_file_count"] == 537
    assert second["changed_original_file_count"] == CHECKER.SECOND_SYNC_CHANGED_ORIGINAL_COUNT == 9
    assert second["range_changed_file_count"] == len(second["changed_files"]) == 7
    assert second["range_introduced_file_count"] == len(second["introduced_files"]) == 12
    assert second["introduced_file_count"] == len(first["introduced_files"]) + 12 == 15
    assert set(first["changed_files"]) & set(second["changed_files"]) == {
        "docs/acceptance/sandbox_threat_model.md", "docs/acceptance/tool_layer_interfaces.md",
        "src/macp/tools/broker.py", "src/macp/tools/registry.py",
    }
    assert set(second["changed_files"]) - set(first["changed_files"]) == {
        "src/macp/sandbox/__init__.py", "src/macp/sandbox/policy.py", "src/macp/tools/__init__.py",
    }
    assert CHECKER.SECOND_SYNC_CRLF_PATHS == {"sandbox/Dockerfile"}
    docker = second["introduced_files"]["sandbox/Dockerfile"]
    assert docker["after_sha256"] == "276104f51a7a226322779b37ab4a8c257f9c29734587572739557456d34939b2"
    assert docker["checkout_crlf_sha256"] == "9b655d8929d75ed101694c133a96dce6752b6a04b4df3855401d6656967209ff"


def test_second_sync_preserves_records_index_and_first_sync_membership(second_synced_tree):
    root, manifest, sync, original = second_synced_tree
    snapshots = {
        path: path.read_bytes()
        for path in (manifest, root / CHECKER.SYNC_RELATIVE, sync, root / ".git/index")
    }
    assert CHECKER.verify(root, manifest, sync) == (len(original), [])
    changed, introduced = CHECKER._synchronized_hashes(
        root, manifest, json.loads(manifest.read_text()), sync,
    )
    assert set(changed) == set(SECOND_ORIGINAL_CHANGED)
    assert set(introduced) == set(INTRODUCED) | set(SECOND_INTRODUCED)
    assert all(path.read_bytes() == data for path, data in snapshots.items())


def test_second_sync_keeps_explicit_first_and_strict_comparisons_distinct(second_synced_tree):
    root, manifest, _, original = second_synced_tree
    count, errors = CHECKER.verify(root, manifest)
    assert count == len(original)
    assert set(errors) == {f"Changed baseline file: {name}" for name in SECOND_ORIGINAL_CHANGED}
    count, errors = CHECKER.verify(root, manifest, root / CHECKER.SYNC_RELATIVE)
    assert count == len(original)
    assert set(errors) == {
        f"Changed {'synchronized introduced' if name in INTRODUCED else 'baseline'} file: {name}"
        for name in SECOND_CHANGED
    }


@pytest.mark.parametrize("name", (*ALL_FILES, *SECOND_INTRODUCED))
@pytest.mark.parametrize("change", ["modify", "delete"])
def test_second_sync_requires_every_old_and_new_path(second_synced_tree, name, change):
    root, manifest, sync, _ = second_synced_tree
    if change == "modify":
        (root / name).write_bytes(b"Unapproved content after the second synchronization.\n")
    else:
        (root / name).unlink()
    _, errors = CHECKER.verify(root, manifest, sync)
    assert len(errors) == 1 and name in errors[0]


@pytest.mark.parametrize("field", [
    "schema_version", "baseline_manifest_sha256", "previous_sync_record_sha256",
    "baseline_commit", "previous_integrated_develop_commit", "integrated_develop_commit",
    "source_develop_commit", "original_file_count", "changed_original_file_count",
    "range_changed_file_count", "range_introduced_file_count", "introduced_file_count",
])
def test_second_record_cannot_replace_pinned_authorization(second_synced_tree, field):
    root, manifest, sync, _ = second_synced_tree
    record = json.loads(sync.read_text())
    record[field] = "forged" if isinstance(record[field], str) else record[field] + 1
    write_json(sync, record)
    with pytest.raises(ValueError, match="pinned authorization"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("field", [
    "previous_integrated_develop_tree", "integrated_develop_tree", "source_develop_tree",
])
def test_second_record_must_match_all_immutable_commit_trees(second_synced_tree, field):
    root, manifest, sync, _ = second_synced_tree
    record = json.loads(sync.read_text())
    record[field] = "0" * 40
    write_json(sync, record)
    with pytest.raises(ValueError, match="pinned Git tree"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("field", [
    "before_blob", "before_sha256", "after_blob", "after_sha256", "mode", "checkout_transform",
])
def test_second_record_cannot_forge_overlapping_file_evidence(second_synced_tree, field):
    root, manifest, sync, _ = second_synced_tree
    record = json.loads(sync.read_text())
    record["changed_files"][SECOND_CHANGED[0]][field] = "forged"
    write_json(sync, record)
    with pytest.raises(ValueError, match="pinned Git evidence"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("field", ["after_sha256", "checkout_crlf_sha256", "checkout_transform"])
def test_dockerfile_cannot_widen_either_exact_hash_or_its_transform(second_synced_tree, field):
    root, manifest, sync, _ = second_synced_tree
    record = json.loads(sync.read_text())
    record["introduced_files"]["sandbox/Dockerfile"][field] = "forged"
    write_json(sync, record)
    with pytest.raises(ValueError, match="pinned Git evidence"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("mutation", ["omit_changed", "omit_added", "exempt_other", "move_added"])
def test_second_record_cannot_omit_or_expand_exact_delta(second_synced_tree, mutation):
    root, manifest, sync, _ = second_synced_tree
    record = json.loads(sync.read_text())
    if mutation == "omit_changed":
        del record["changed_files"][SECOND_CHANGED[0]]
    elif mutation == "omit_added":
        del record["introduced_files"][SECOND_INTRODUCED[0]]
    elif mutation == "exempt_other":
        record["changed_files"][".gitattributes"] = record["changed_files"][SECOND_CHANGED[0]]
    else:
        record["changed_files"][SECOND_INTRODUCED[0]] = record["introduced_files"].pop(SECOND_INTRODUCED[0])
    write_json(sync, record)
    with pytest.raises(ValueError, match="exact pinned Git delta"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("relative", [CHECKER.MANIFEST_RELATIVE, CHECKER.SYNC_RELATIVE])
def test_second_sync_cannot_rewrite_historical_whitespace(second_synced_tree, relative):
    root, manifest, sync, _ = second_synced_tree
    path = root / relative
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="(baseline manifest|first synchronization record) changed"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("field", ["SYNC_COMMIT", "SECOND_SYNC_COMMIT", "SECOND_SYNC_SOURCE_COMMIT"])
def test_second_sync_requires_all_pinned_commit_objects(second_synced_tree, field):
    root, manifest, sync, _ = second_synced_tree
    oid = getattr(CHECKER, field)
    object_path = root / ".git/objects" / oid[:2] / oid[2:]
    object_path.chmod(stat.S_IWRITE | stat.S_IREAD)
    object_path.unlink()
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        CHECKER.verify(root, manifest, sync)


def test_second_sync_rejects_head_without_second_authorized_history(second_synced_tree):
    root, manifest, sync, _ = second_synced_tree
    git(root, "update-ref", "HEAD", CHECKER.SYNC_COMMIT)
    with pytest.raises(ValueError, match="HEAD does not contain the second"):
        CHECKER.verify(root, manifest, sync)
    assert CHECKER._default_sync_record(root) == root / CHECKER.SYNC_RELATIVE


def test_equal_tree_source_must_also_be_a_pinned_merge_parent(second_synced_tree, monkeypatch):
    root, manifest, sync, _ = second_synced_tree
    record = json.loads(sync.read_text())
    unrelated = git(
        root, "commit-tree", record["source_develop_tree"], "-p", CHECKER.SYNC_COMMIT,
        "-m", "test: equal content is not source provenance",
    ).decode().strip()
    monkeypatch.setattr(CHECKER, "SECOND_SYNC_SOURCE_COMMIT", unrelated)
    record["source_develop_commit"] = unrelated
    write_json(sync, record)
    with pytest.raises(ValueError, match="not a merge parent"):
        CHECKER.verify(root, manifest, sync)


def test_merge_parent_must_also_have_equal_pinned_source_tree(second_synced_tree, monkeypatch):
    root, manifest, sync, _ = second_synced_tree
    record = json.loads(sync.read_text())
    wrong_tree = record["previous_integrated_develop_tree"]
    source = git(root, "commit-tree", wrong_tree, "-p", CHECKER.SYNC_COMMIT, "-m", "test: wrong source tree").decode().strip()
    merged = git(
        root, "commit-tree", record["integrated_develop_tree"], "-p", CHECKER.SYNC_COMMIT,
        "-p", source, "-m", "test: merge changes source content",
    ).decode().strip()
    git(root, "update-ref", "HEAD", merged)
    monkeypatch.setattr(CHECKER, "SECOND_SYNC_SOURCE_COMMIT", source)
    monkeypatch.setattr(CHECKER, "SECOND_SYNC_COMMIT", merged)
    record.update(source_develop_commit=source, integrated_develop_commit=merged, source_develop_tree=wrong_tree)
    write_json(sync, record)
    with pytest.raises(ValueError, match="does not preserve the pinned source develop tree"):
        CHECKER.verify(root, manifest, sync)


def test_second_sync_must_itself_descend_from_first_not_only_share_head(second_synced_tree, monkeypatch):
    root, manifest, sync, _ = second_synced_tree
    record = json.loads(sync.read_text())
    tree = record["integrated_develop_tree"]
    source = git(root, "commit-tree", tree, "-m", "test: disconnected source").decode().strip()
    merged = git(root, "commit-tree", tree, "-p", source, "-m", "test: disconnected sync").decode().strip()
    head = git(root, "commit-tree", tree, "-p", CHECKER.SYNC_COMMIT, "-p", merged, "-m", "test: joint head").decode().strip()
    git(root, "update-ref", "HEAD", head)
    monkeypatch.setattr(CHECKER, "SECOND_SYNC_SOURCE_COMMIT", source)
    monkeypatch.setattr(CHECKER, "SECOND_SYNC_COMMIT", merged)
    record.update(source_develop_commit=source, integrated_develop_commit=merged)
    write_json(sync, record)
    with pytest.raises(ValueError, match="second synchronization does not descend from the first"):
        CHECKER.verify(root, manifest, sync)


@pytest.mark.parametrize("name", [CHANGED[0], INTRODUCED[0], SECOND_INTRODUCED[0]])
def test_second_sync_never_promotes_arbitrary_future_head_content(second_synced_tree, name):
    root, manifest, sync, original = second_synced_tree
    (root / "later-a-addition.txt").write_bytes(b"Unrelated additive work.\n")
    git(root, "add", "later-a-addition.txt")
    git(root, "commit", "-m", "test: later additive work")
    assert CHECKER._default_sync_record(root) == sync
    assert CHECKER.verify(root, manifest, sync) == (len(original), [])
    (root / name).write_bytes(b"Unapproved future commit.\n")
    git(root, "add", "--", name)
    git(root, "commit", "-m", "test: arbitrary later drift")
    assert CHECKER._default_sync_record(root) == sync
    assert len(CHECKER.verify(root, manifest, sync)[1]) == 1


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_only_complete_pinned_dockerfile_lf_or_crlf_bytes_are_allowed(second_synced_tree, newline):
    root, manifest, sync, original = second_synced_tree
    path = root / "sandbox/Dockerfile"
    path.write_bytes(path.read_bytes().replace(b"\n", newline))
    assert CHECKER.verify(root, manifest, sync) == (len(original), [])


@pytest.mark.parametrize("mutation", ["mixed", "extra_newline", "extra_carriage_return"])
def test_dockerfile_is_not_generally_newline_normalized(second_synced_tree, mutation):
    root, manifest, sync, _ = second_synced_tree
    path = root / "sandbox/Dockerfile"
    data = path.read_bytes()
    if mutation == "mixed":
        data = data.replace(b"\n", b"\r\n", 1)
    elif mutation == "extra_newline":
        data += b"\n"
    else:
        data = data.replace(b"\n", b"\r\r\n")
    path.write_bytes(data)
    assert CHECKER.verify(root, manifest, sync)[1] == [
        "Changed synchronized introduced file: sandbox/Dockerfile",
    ]


@pytest.mark.parametrize("name", [SECOND_CHANGED[0], INTRODUCED[-1], SECOND_INTRODUCED[-1]])
def test_no_other_second_sync_path_gets_a_crlf_exception(second_synced_tree, name):
    root, manifest, sync, _ = second_synced_tree
    path = root / name
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert len(CHECKER.verify(root, manifest, sync)[1]) == 1


@pytest.mark.parametrize("arguments", [(), ("--sync-record", str(CHECKER.SECOND_SYNC_RELATIVE))])
def test_second_default_and_explicit_cli_report_cumulative_and_range_counts(second_synced_tree, monkeypatch, capsys, arguments):
    root, _, _, _ = second_synced_tree
    assert run_main(root, monkeypatch, *arguments) == 0
    output = capsys.readouterr().out
    assert "8 original files: 1 unchanged; 7 exactly synchronized" in output
    assert "Verified all 15 files introduced" in output
    assert "7 exact replacements, 12 additions" in output
    assert "merge tree equals source develop" in output


@pytest.mark.parametrize("missing", ["record", "commit"])
def test_second_default_cannot_silently_downgrade_after_missing_evidence(second_synced_tree, monkeypatch, capsys, missing):
    root, _, sync, _ = second_synced_tree
    if missing == "record":
        sync.unlink()
    else:
        oid = CHECKER.SECOND_SYNC_COMMIT
        object_path = root / ".git/objects" / oid[:2] / oid[2:]
        object_path.chmod(stat.S_IWRITE | stat.S_IREAD)
        object_path.unlink()
    assert run_main(root, monkeypatch) == 1
    assert "cannot be verified" in capsys.readouterr().out


def test_second_sync_batches_object_checks_and_never_writes_git(second_synced_tree, monkeypatch):
    root, manifest, sync, _ = second_synced_tree
    original_git = CHECKER._git
    commands = []

    def capture(root, *args, **kwargs):
        commands.append(args)
        return original_git(root, *args, **kwargs)

    monkeypatch.setattr(CHECKER, "_git", capture)
    assert not CHECKER.verify(root, manifest, sync)[1]
    assert len(commands) == 13
    assert sum(args[:2] == ("cat-file", "--batch") for args in commands) == 4
    assert {args[0] for args in commands} == {"ls-tree", "cat-file", "merge-base"}
