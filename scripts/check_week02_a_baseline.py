"""Verify Member A's raw entry snapshot or its two pinned develop synchronizations.

The default selects the latest recorded synchronization only when its fixed commit is
an ancestor of HEAD. ``--strict`` retains the original entry-state comparison;
``--sync-record`` explicitly selects a record, not a new authorization range.
No mode refreshes hashes, normalizes working bytes, or writes Git state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path, PurePosixPath

BASELINE_COMMIT = "a6f926f2cf0345b7c995e12127112df359385e81"
SYNC_COMMIT = "d5a4bfdecc157647a81b85f473c7e6da80c970e9"
BASELINE_MANIFEST_SHA256 = "611e3194fb900fcbedcb1fe4bf087a9220a7b0a21da577a297b803b48e39dfd9"
ORIGINAL_FILE_COUNT = 537
CHANGED_FILE_COUNT = 6
INTRODUCED_FILE_COUNT = 3
MANIFEST_RELATIVE = Path("docs/acceptance/week-02-member-a-baseline.json")
SYNC_RELATIVE = Path("docs/acceptance/week-02-member-a-develop-sync.json")
SECOND_SYNC_COMMIT = "8c7ca1b9bb06f368325a9707b24f8d1732dfb602"
SECOND_SYNC_SOURCE_COMMIT = "44675099b590cfbda73129a062c05a8507415cad"
FIRST_SYNC_RECORD_SHA256 = "b296d144ac28c3022d3e740a40fdca53caa772376940d2908d96d74b16e851ce"
SECOND_SYNC_CHANGED_FILE_COUNT = 7
SECOND_SYNC_INTRODUCED_FILE_COUNT = 12
SECOND_SYNC_CHANGED_ORIGINAL_COUNT = 9
SECOND_SYNC_RELATIVE = Path("docs/acceptance/week-02-member-a-develop-sync-20261122.json")
# This checkout had core.autocrlf=true for this newly introduced, un-attributed
# path. Accept its two pinned complete raw hashes; never normalize the worktree.
SECOND_SYNC_CRLF_PATHS = frozenset({"sandbox/Dockerfile"})
ContentHashes = str | tuple[str, str]


def content_digest(files: dict[str, str]) -> str:
    payload = "\n".join(f"{path}\0{digest}" for path, digest in sorted(files.items()))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _git(root: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    """Read local Git objects without replacement refs, lazy fetching, or locks."""
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, input=input_bytes,
        check=True, timeout=30, env={
            **os.environ,
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
        },
    ).stdout


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    try:
        _git(root, "merge-base", "--is-ancestor", ancestor, descendant)
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 1:
            return False
        raise
    return True


def _relative_path(relative: str) -> None:
    path = PurePosixPath(relative)
    if (
        not relative or path.is_absolute() or ".." in path.parts
        or "\\" in relative or ":" in relative or path.as_posix() != relative
        or relative == "."
    ):
        raise ValueError("The baseline contains an invalid relative path.")


def _manifest(root: Path, manifest_path: Path) -> dict:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["schema_version"] != "member-a-baseline/1":
        raise ValueError("Unsupported Member A baseline schema.")
    expected = manifest["files"]
    if content_digest(expected) != manifest["entry_files_sha256"]:
        raise ValueError("The baseline manifest has an inconsistent content digest.")
    original_paths = _git(
        root, "ls-tree", "-rz", "--name-only", manifest["baseline_commit"]
    ).decode("utf-8").rstrip("\0").split("\0")
    if set(original_paths) != set(expected):
        raise ValueError("The manifest does not cover the pinned Git path set.")
    if len(expected) != manifest["existing_file_count"]:
        raise ValueError("The baseline manifest has an inconsistent file count.")
    for relative in expected:
        _relative_path(relative)
    return manifest


def _objects(root: Path, expected: dict[str, str]) -> dict[str, bytes]:
    """Verify many immutable objects in one binary-safe cat-file process."""
    output = _git(
        root, "cat-file", "--batch",
        input_bytes="".join(f"{oid}\n" for oid in expected).encode("ascii"),
    )
    objects = {}
    position = 0
    for oid, kind in expected.items():
        end = output.find(b"\n", position)
        header = output[position:end].decode("ascii").split()
        if end < 0 or len(header) != 3 or header[:2] != [oid, kind]:
            raise ValueError("A pinned Git object is missing or has the wrong type.")
        size = int(header[2])
        data = output[end + 1:end + 1 + size]
        if size < 0 or len(data) != size or output[end + 1 + size:end + 2 + size] != b"\n":
            raise ValueError("A pinned Git object is truncated.")
        object_bytes = f"{kind} {size}\0".encode("ascii") + data
        if hashlib.sha1(object_bytes).hexdigest() != oid:
            raise ValueError("A pinned Git object's content does not match its ID.")
        objects[oid] = data
        position = end + 2 + size
    if position != len(output):
        raise ValueError("Unexpected trailing Git object data.")
    return objects


def _tree(root: Path, commit: str) -> dict[str, tuple[str, str]]:
    result = {}
    for entry in _git(root, "ls-tree", "-rz", "--full-tree", commit).split(b"\0"):
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        mode, kind, oid = metadata.decode("ascii").split()
        relative = name.decode("utf-8")
        _relative_path(relative)
        if kind != "blob" or mode not in {"100644", "100755"} or relative in result:
            raise ValueError("The pinned synchronization tree contains an unsupported entry.")
        result[relative] = (mode, oid)
    return result


def _synchronized_hashes(
    root: Path, manifest_path: Path, manifest: dict, sync_record_path: Path,
) -> tuple[dict[str, ContentHashes], dict[str, ContentHashes]]:
    """Authorize exactly the fixed Git delta, never arbitrary record-supplied hashes."""
    if hashlib.sha256(manifest_path.read_bytes()).hexdigest() != BASELINE_MANIFEST_SHA256:
        raise ValueError("The original Member A baseline manifest changed.")
    record = json.loads(sync_record_path.read_text(encoding="utf-8"))
    if record.get("schema_version") == "member-a-develop-sync/2":
        return _second_synchronized_hashes(root, manifest_path, manifest, record)
    required = {
        "schema_version": "member-a-develop-sync/1",
        "baseline_manifest_sha256": BASELINE_MANIFEST_SHA256,
        "baseline_commit": BASELINE_COMMIT,
        "integrated_develop_commit": SYNC_COMMIT,
        "original_file_count": ORIGINAL_FILE_COUNT,
        "changed_original_file_count": CHANGED_FILE_COUNT,
        "introduced_file_count": INTRODUCED_FILE_COUNT,
    }
    if any(record.get(key) != value for key, value in required.items()):
        raise ValueError("The synchronization record does not match the pinned authorization.")
    if (
        manifest["baseline_commit"] != BASELINE_COMMIT
        or manifest["existing_file_count"] != ORIGINAL_FILE_COUNT
    ):
        raise ValueError("The synchronization belongs to another baseline.")

    commits = _objects(root, {BASELINE_COMMIT: "commit", SYNC_COMMIT: "commit"})
    for commit, field in (
        (BASELINE_COMMIT, "baseline_tree"), (SYNC_COMMIT, "integrated_develop_tree"),
    ):
        header = commits[commit].split(b"\n", 1)[0].decode("ascii")
        if header != f"tree {record[field]}":
            raise ValueError("The synchronization record does not match the pinned Git tree.")
    if not _is_ancestor(root, BASELINE_COMMIT, SYNC_COMMIT):
        raise ValueError("The authorized synchronization does not descend from the baseline.")
    if not _is_ancestor(root, SYNC_COMMIT, "HEAD"):
        raise ValueError("HEAD does not contain the authorized synchronization.")

    before, after = _tree(root, BASELINE_COMMIT), _tree(root, SYNC_COMMIT)
    if set(before) != set(manifest["files"]) or set(before) - set(after):
        raise ValueError("The synchronization removed or replaced the original path set.")
    changed = {path for path in before if before[path] != after[path]}
    introduced = set(after) - set(before)
    if (
        len(changed) != CHANGED_FILE_COUNT or len(introduced) != INTRODUCED_FILE_COUNT
        or set(record["changed_files"]) != changed
        or set(record["introduced_files"]) != introduced
    ):
        raise ValueError("The synchronization record does not cover the exact pinned Git delta.")
    blobs = _objects(root, {
        oid: "blob" for path in changed | introduced
        for oid in ([before[path][1], after[path][1]] if path in changed else [after[path][1]])
    })
    expected_changed, expected_introduced = {}, {}
    for path in sorted(changed | introduced):
        mode, oid = after[path]
        after_hash = hashlib.sha256(blobs[oid]).hexdigest()
        expected = {"mode": mode, "after_blob": oid, "after_sha256": after_hash}
        if path in changed:
            if before[path][0] != mode:
                raise ValueError("The synchronization cannot change a baseline file mode.")
            expected.update({
                "before_blob": before[path][1],
                "before_sha256": manifest["files"][path],
            })
            actual_record = record["changed_files"][path]
            expected_changed[path] = after_hash
        else:
            actual_record = record["introduced_files"][path]
            expected_introduced[path] = after_hash
        if actual_record != expected:
            raise ValueError(f"Synchronization hashes do not match pinned Git evidence: {path}")
    return expected_changed, expected_introduced


def _second_synchronized_hashes(
    root: Path, manifest_path: Path, manifest: dict, record: dict,
) -> tuple[dict[str, ContentHashes], dict[str, ContentHashes]]:
    """Layer the second exact delta over the immutable first synchronization."""
    required = {
        "schema_version": "member-a-develop-sync/2",
        "baseline_manifest_sha256": BASELINE_MANIFEST_SHA256,
        "previous_sync_record_sha256": FIRST_SYNC_RECORD_SHA256,
        "baseline_commit": BASELINE_COMMIT,
        "previous_integrated_develop_commit": SYNC_COMMIT,
        "integrated_develop_commit": SECOND_SYNC_COMMIT,
        "source_develop_commit": SECOND_SYNC_SOURCE_COMMIT,
        "original_file_count": ORIGINAL_FILE_COUNT,
        "changed_original_file_count": SECOND_SYNC_CHANGED_ORIGINAL_COUNT,
        "range_changed_file_count": SECOND_SYNC_CHANGED_FILE_COUNT,
        "range_introduced_file_count": SECOND_SYNC_INTRODUCED_FILE_COUNT,
        "introduced_file_count": INTRODUCED_FILE_COUNT + SECOND_SYNC_INTRODUCED_FILE_COUNT,
    }
    if any(record.get(key) != value for key, value in required.items()):
        raise ValueError("The second synchronization does not match the pinned authorization.")
    previous_path = root / SYNC_RELATIVE
    if hashlib.sha256(previous_path.read_bytes()).hexdigest() != FIRST_SYNC_RECORD_SHA256:
        raise ValueError("The first synchronization record changed.")
    previous_record = json.loads(previous_path.read_text(encoding="utf-8"))
    if previous_record.get("schema_version") != "member-a-develop-sync/1":
        raise ValueError("The first synchronization record has the wrong schema.")
    changed, introduced = _synchronized_hashes(root, manifest_path, manifest, previous_path)
    expected_before = {**manifest["files"], **changed, **introduced}
    commits = _objects(root, {
        SYNC_COMMIT: "commit", SECOND_SYNC_COMMIT: "commit", SECOND_SYNC_SOURCE_COMMIT: "commit",
    })
    for commit, field in (
        (SYNC_COMMIT, "previous_integrated_develop_tree"),
        (SECOND_SYNC_COMMIT, "integrated_develop_tree"),
        (SECOND_SYNC_SOURCE_COMMIT, "source_develop_tree"),
    ):
        if commits[commit].split(b"\n", 1)[0].decode("ascii") != f"tree {record[field]}":
            raise ValueError("The second synchronization does not match a pinned Git tree.")
    if record["integrated_develop_tree"] != record["source_develop_tree"]:
        raise ValueError("The merge does not preserve the pinned source develop tree.")
    if f"parent {SECOND_SYNC_SOURCE_COMMIT}".encode() not in commits[SECOND_SYNC_COMMIT].split(b"\n\n", 1)[0].splitlines():
        raise ValueError("The pinned source develop commit is not a merge parent.")
    if not _is_ancestor(root, SYNC_COMMIT, SECOND_SYNC_COMMIT):
        raise ValueError("The second synchronization does not descend from the first.")
    if not _is_ancestor(root, SECOND_SYNC_COMMIT, "HEAD"):
        raise ValueError("HEAD does not contain the second authorized synchronization.")
    before, after = _tree(root, SYNC_COMMIT), _tree(root, SECOND_SYNC_COMMIT)
    if set(before) != set(expected_before) or set(before) - set(after):
        raise ValueError("The second synchronization removed or replaced previous paths.")
    delta = {path for path in before if before[path] != after[path]}
    added = set(after) - set(before)
    if (
        len(delta) != SECOND_SYNC_CHANGED_FILE_COUNT
        or len(added) != SECOND_SYNC_INTRODUCED_FILE_COUNT
        or set(record["changed_files"]) != delta
        or set(record["introduced_files"]) != added
        or not SECOND_SYNC_CRLF_PATHS.issubset(added)
    ):
        raise ValueError("The second record does not cover the exact pinned Git delta.")
    blobs = _objects(root, {
        oid: "blob" for path in delta | added
        for oid in ([before[path][1], after[path][1]] if path in delta else [after[path][1]])
    })
    for path in sorted(delta | added):
        mode, oid = after[path]
        data = blobs[oid]
        expected = {
            "mode": mode, "after_blob": oid,
            "after_sha256": hashlib.sha256(data).hexdigest(),
            "checkout_transform": "identity-or-lf-to-crlf" if path in SECOND_SYNC_CRLF_PATHS else "identity",
        }
        accepted: ContentHashes = expected["after_sha256"]
        if path in SECOND_SYNC_CRLF_PATHS:
            if b"\r" in data:
                raise ValueError("The pinned CRLF checkout requires an LF-only Git blob.")
            expected["checkout_crlf_sha256"] = hashlib.sha256(data.replace(b"\n", b"\r\n")).hexdigest()
            accepted = (expected["after_sha256"], expected["checkout_crlf_sha256"])
        if path in delta:
            if before[path][0] != mode:
                raise ValueError("The second synchronization cannot change a file mode.")
            expected.update({
                "before_blob": before[path][1],
                "before_sha256": expected_before[path],
            })
            actual_record = record["changed_files"][path]
        else:
            actual_record = record["introduced_files"][path]
        if actual_record != expected:
            raise ValueError(f"Second synchronization hashes do not match pinned Git evidence: {path}")
        (changed if path in manifest["files"] else introduced)[path] = accepted
    if len(changed) != SECOND_SYNC_CHANGED_ORIGINAL_COUNT or len(introduced) != required["introduced_file_count"]:
        raise ValueError("The cumulative second synchronization counts do not match.")
    return changed, introduced


def verify(
    root: Path, manifest_path: Path, sync_record_path: Path | None = None,
) -> tuple[int, list[str]]:
    """Check raw bytes; omitting the sync record retains the old strict mode.

    The returned count always counts original files, not introduced files.
    Sync-introduced files are independently mandatory and cannot become additive
    exclusions. Unrelated new A files remain outside this historical baseline.
    """
    manifest = _manifest(root, manifest_path)
    changed, introduced = (
        _synchronized_hashes(root, manifest_path, manifest, sync_record_path)
        if sync_record_path is not None else ({}, {})
    )
    expected = {**manifest["files"], **changed, **introduced}
    hashes = {}
    errors = []
    for relative, expected_hash in expected.items():
        path = root / relative
        label = "synchronized introduced" if relative in introduced else "baseline"
        if not path.is_file():
            errors.append(f"Missing {label} file: {relative}")
            continue
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        hashes[relative] = actual
        if actual not in (expected_hash if isinstance(expected_hash, tuple) else (expected_hash,)):
            errors.append(f"Changed {label} file: {relative}")
    restored = {
        path: manifest["files"][path] if path in changed else digest
        for path, digest in hashes.items() if path not in introduced
    }
    if not errors and content_digest(restored) != manifest["entry_files_sha256"]:
        errors.append("The recorded entry-state content digest changed.")
    return len(restored), errors


def _default_sync_record(root: Path) -> Path | None:
    for commit, relative in (
        (SECOND_SYNC_COMMIT, SECOND_SYNC_RELATIVE), (SYNC_COMMIT, SYNC_RELATIVE),
    ):
        try:
            _git(root, "cat-file", "-e", f"{commit}^{{commit}}")
        except subprocess.CalledProcessError as exc:
            if (root / relative).exists():
                raise ValueError("The recorded synchronization requires its pinned Git objects.") from exc
            continue
        if _is_ancestor(root, commit, "HEAD"):
            return root / relative
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--strict", action="store_true",
        help="Compare only the original raw entry snapshot; allow no synchronization.",
    )
    mode.add_argument(
        "--sync-record", type=Path,
        help="Explicit record for the fixed authorized sync, relative to --root.",
    )
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        sync_record = (
            root / args.sync_record if args.sync_record is not None
            else None if args.strict else _default_sync_record(root)
        )
        count, errors = verify(root, root / MANIFEST_RELATIVE, sync_record)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        print("The pinned Member A baseline cannot be verified.")
        return 1
    for error in errors:
        print(error)
    if errors:
        return 1
    if sync_record is not None:
        second = json.loads(sync_record.read_text(encoding="utf-8"))["schema_version"] == "member-a-develop-sync/2"
        changed_count = SECOND_SYNC_CHANGED_ORIGINAL_COUNT if second else CHANGED_FILE_COUNT
        added_count = INTRODUCED_FILE_COUNT + (SECOND_SYNC_INTRODUCED_FILE_COUNT if second else 0)
        commit = SECOND_SYNC_COMMIT if second else SYNC_COMMIT
        print(
            f"Verified {count} original files: {count - changed_count} unchanged; "
            f"{changed_count} exactly synchronized from {BASELINE_COMMIT[:7]} "
            f"to {commit[:7]}."
        )
        print(f"Verified all {added_count} files introduced by that pinned Git range.")
        if second:
            print(
                f"Second range {SYNC_COMMIT[:7]}..{SECOND_SYNC_COMMIT[:7]}: "
                f"{SECOND_SYNC_CHANGED_FILE_COUNT} exact replacements, "
                f"{SECOND_SYNC_INTRODUCED_FILE_COUNT} additions; "
                f"merge tree equals source develop {SECOND_SYNC_SOURCE_COMMIT[:7]}."
            )
        print("The raw historical baseline is unchanged; synchronized files are not called unchanged.")
        return 0
    print(f"Verified {count} original files against the recorded Member A entry snapshot.")
    print("Existing code, tests, fixtures, plans, acceptance records, and dependencies are unchanged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
