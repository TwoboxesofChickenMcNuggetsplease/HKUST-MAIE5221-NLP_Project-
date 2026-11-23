"""Read-only source freeze check for the Week 3 A overlay; no fetch or baseline regeneration."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

RECORD = "docs/acceptance/week-03-member-a-baseline.json"
RECORD_SHA256 = "f8845513f78076efc1fba520bf59ccb61196c819a5ca57f40b1ef50800063e99"
A_RECORD = "docs/acceptance/week-02-member-a-baseline.json"
B_RECORD = "docs/acceptance/week-02-member-b-baseline.json"
CARDS = "docs/team_execution_and_acceptance.md"
PLAN = "docs/multi_agent_collaborative_platform_implementation_plan_v1.1.md"
HOST_PREFIXES = ("src/macp/workspace/", "src/macp/runtime/")
FROZEN_ADDITION_PREFIXES = ("src/macp/", "evoagentx/", "examples/", "tests/data/repair_fixtures/", "configs/")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=root, input=data, capture_output=True, check=True, timeout=30,
        env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1",
             "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"},
    ).stdout


def tree(root, commit):
    entries = {}
    for field in git(root, "ls-tree", "-rz", "--full-tree", commit).split(b"\0"):
        if not field:
            continue
        meta, name = field.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        relative = name.decode("utf-8")
        require(kind == "blob" and mode in ("100644", "100755") and relative not in entries
                and not relative.startswith("/") and not set(relative.split("/")) & {"", ".", ".."}
                and ":" not in relative and "\\" not in relative, "Unexpected fixed-tree entry.")
        entries[relative] = mode, oid
    return entries


def blobs(root, ids):
    ordered = sorted(set(ids))
    raw = git(root, "cat-file", "--batch", data="".join(f"{oid}\n" for oid in ordered).encode("ascii"))
    result, pos = {}, 0
    for oid in ordered:
        end = raw.index(b"\n", pos)
        actual, kind, size = raw[pos:end].decode("ascii").split()
        pos, size = end + 1, int(size)
        value = raw[pos:pos + size]
        require(actual == oid and kind == "blob" and size >= 0 and len(value) == size
                and raw[pos + size:pos + size + 1] == b"\n", "Missing or malformed pinned blob.")
        result[oid] = value
        pos += size + 1
    require(pos == len(raw), "Unexpected data after the pinned blobs.")
    return result


def index_files(root):
    result = {}
    for entry in git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if entry:
            metadata, name = entry.split(b"\t", 1)
            mode, oid, stage = metadata.decode("ascii").split()
            require(stage == "0", f"Unmerged index: {name.decode('utf-8')}")
            result[name.decode("utf-8")] = mode, oid
    return result


def raw_file(root, relative):
    path = root.joinpath(*relative.split("/"))
    for component in (path, *path.parents):
        if component == root:
            break
        info = component.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                f"Link or reparse point in frozen tree: {relative}")
    require(path.is_file(), f"Missing regular file: {relative}")
    return path.read_bytes()


def plan_hashes(cards, plan):
    card_lines, plan_lines = cards.splitlines(keepends=True), plan.splitlines(keepends=True)

    def one(lines, prefix):
        matches = [i for i, line in enumerate(lines) if line.startswith(prefix)]
        require(len(matches) == 1, f"Missing or ambiguous Week 1 plan marker: {prefix!r}")
        return matches[0]

    first, last = one(card_lines, b"## Week 1:"), one(card_lines, b"## Week 2:")
    require(first < last, "The Week 1 section is out of order.")
    cells = []
    for member in b"ABCD":
        row = plan_lines[one(plan_lines, b"| **Member " + bytes((member,)) + b" -")].split(b"|")
        require(len(row) == 6, "Unexpected protected ownership table shape.")
        cells.append(row[2])
    return {
        "team_card_week1_section": sha(b"".join(card_lines[first:last])),
        "team_card_week1_gate": sha(card_lines[one(card_lines, b"| Week 1 - November 8 |")]),
        "plan_week1_owner_cells": sha(b"\0".join(cells)),
        "plan_week1_gate": sha(plan_lines[one(plan_lines, b"| **Week 1 - Nov 8** |")]),
    }


def verify(root: Path) -> dict:
    record_bytes = raw_file(root, RECORD)
    require(sha(record_bytes) == RECORD_SHA256, "The Week 3 freeze record differs from its pin.")
    record = json.loads(record_bytes)
    entry = record["entry_commit"]
    git(root, "merge-base", "--is-ancestor", entry, "HEAD")
    require(git(root, "rev-parse", entry + "^{tree}").decode().strip() == record["entry_tree"],
            "The pinned Week 3 entry tree does not match.")
    base, historic_a, historic_b, original_plans = (tree(root, record[key]) for key in (
        "entry_commit", "historic_a_commit", "historic_b_commit", "pre_amendment_plan_commit"))
    originals = blobs(root, [oid for _mode, oid in base.values()] + [original_plans[name][1] for name in (CARDS, PLAN)])
    source = {name: originals[oid] for name, (_mode, oid) in base.items()}
    require(len(base) == record["entry_file_count"] and sha("\n".join(
        f"{name}\0{sha(source[name])}" for name in sorted(source)).encode()) == record["entry_blob_map_sha256"],
        "Entry paths or their SHA-256 map do not match the pin.")
    for name, expected in record["pinned_historical_records_sha256"].items():
        require(sha(source[name]) == expected == sha(raw_file(root, name)), f"Historical record changed: {name}")
    original = json.loads(source[A_RECORD])
    frozen = json.loads(source[B_RECORD])["frozen_v1_files"]
    require(original["baseline_commit"] == record["historic_a_commit"] and set(original["files"]) == set(historic_a)
            and len(historic_a) == 537, "Incomplete historic A snapshot.")
    require(json.loads(source[B_RECORD])["baseline_commit"] == record["historic_b_commit"] and len(frozen) == 62
            and all(historic_b[name] == base[name] for name in frozen), "A frozen B/v1 Git blob changed before Week 3.")
    both_plans = record["protected_week1_plan_sha256"]
    require(plan_hashes(source[CARDS], source[PLAN]) == both_plans
            and plan_hashes(*(originals[original_plans[name][1]] for name in (CARDS, PLAN))) == both_plans,
            "The pre-amendment Week 1 card, owner cells or gates differ.")
    inherited = sorted(name for name in historic_a if historic_a[name] != base.get(name))
    require(inherited == record["inherited_differences_from_historic_a_at_entry"], "Historic A differences differ from the pin.")
    allowed = set(record["allowed_preexisting_additive_host_files"])
    require(len(allowed) == 13 and allowed <= set(base) and not allowed.intersection(historic_a)
            and all(name.startswith(HOST_PREFIXES) for name in allowed), "Invalid pre-existing host exceptions.")
    checkout = record["permitted_checkout_crlf_sha256"]
    for name, expected in checkout.items():
        require(b"\r" not in source[name] and sha(source[name].replace(b"\n", b"\r\n")) == expected,
                f"Bad checkout-form pin: {name}")
    index, errors, changed, alternate, disk = index_files(root), [], [], [], {}
    for name, (mode, oid) in base.items():
        indexed = index.get(name)
        if indexed is None or indexed[0] != mode or (name not in allowed and indexed[1] != oid):
            errors.append(f"Deleted, mode-changed, or modified in index: {name}")
        try:
            digest = sha(raw_file(root, name))
        except (OSError, ValueError):
            errors.append(f"Missing, linked, or unreadable on disk: {name}")
            continue
        disk[name] = digest
        if digest == sha(source[name]):
            continue
        if name in allowed:
            changed.append(name)
        elif checkout.get(name) == digest:
            alternate.append(name)
        else:
            errors.append(f"Frozen working bytes changed: {name}")
    extra = (set(index) | {name.decode("utf-8") for name in git(root, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0") if name}) - set(base)
    for name in sorted(extra):
        if (name.startswith(FROZEN_ADDITION_PREFIXES) and not name.startswith(HOST_PREFIXES)) or name.startswith("docs/acceptance/week-01"):
            errors.append(f"New path in a frozen namespace: {name}")
    require(not errors, "\n".join(errors))
    return {"entry_commit": entry, "entry_tree": record["entry_tree"], "entry_files_checked": len(base),
            "protected_existing_files": len(base) - len(allowed), "observed_host_byte_changes": sorted(changed),
            "exact_checkout_variants_used": sorted(alternate), "unchanged_historical_manifest_files": 6,
            "historic_a_files": len(historic_a), "inherited_git_differences": inherited,
            "historic_a_raw_matches_on_this_checkout": sum(disk[n] == h for n, h in original["files"].items()),
            "historic_b_frozen_v1_git_matches": len(frozen),
            "historic_b_frozen_v1_raw_matches_on_this_checkout": sum(disk[n] == h for n, h in frozen.items()),
            "protected_week1_plans": both_plans, "additive_paths_not_certified": len(extra)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.root.resolve(strict=True)), indent=2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"Week 3 A freeze verification failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
