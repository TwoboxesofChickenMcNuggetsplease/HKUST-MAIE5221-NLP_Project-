"""Exercise pinned-reference setup with a fake Git executable, never a network."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
POWERSHELL = shutil.which("powershell.exe") or shutil.which("pwsh")
REAL_GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(POWERSHELL is None, reason="PowerShell is unavailable")

PINS = {
    "evoagentx": ("EvoAgentX/EvoAgentX", "e3df900662443e94dd92141be5633b040a69a70a"),
    "deepseek-superagent": (
        "deepseek-ai/dsh-superagent-prototype", "6337fc823ce20251c8de8085948165c81aaa701e"
    ),
    "mini-swe-agent": ("SWE-agent/mini-swe-agent", "04d809ceab9df28f9adaed044884180159172930"),
    "owl": ("camel-ai/owl", "4e5e6e2c427eca82ce1f4db2c77dee1fa546e1fc"),
    "chatdev": ("OpenBMB/ChatDev", "464a681ba7bda869db97a50c5fa707c9a0fb57a0"),
    "chatdev1": ("OpenBMB/ChatDev", "31fd994416a251ecdeb1f0a73c329271743bfb56"),
    "aflow": ("FoundationAgents/AFlow", "3f457218fc716093fe53f6df8a5d5e6379d66346"),
}

FAKE_GIT = r'''
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
with Path(os.environ["MACP_TEST_GIT_LOG"]).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(args) + "\n")
if os.environ.get("GIT_NO_LAZY_FETCH") != "1":
    raise SystemExit("Automatic lazy fetching must be disabled for every Git call")
while args and (args[0] == "--no-optional-locks" or args[0] == "-c"):
    args = args[1:] if args[0] == "--no-optional-locks" else args[2:]
if args == ["--version"]:
    print("git version 2.45.0")
    raise SystemExit(0)
if args[0] == "clone":
    target = Path(args[-1])
    if os.environ.get("MACP_TEST_GIT_FAIL") == "clone":
        print("Simulated clone failure", file=sys.stderr)
        raise SystemExit(73)
    target.mkdir()
    (target / ".git").mkdir()
    (target / ".git" / "fake-state.json").write_text(json.dumps({
        "url": args[-2], "head": "unselected", "dirty": False, "shallow": False,
    }), encoding="utf-8")
    raise SystemExit(0)
if args[0] != "-C":
    raise SystemExit("Unexpected Git invocation")
target = Path(args[1]).resolve()
args = args[2:]
state_file = target / ".git" / "fake-state.json"
state = json.loads(state_file.read_text(encoding="utf-8"))
if os.environ.get("MACP_TEST_GIT_FAIL") == "status" and args[0] == "status":
    print("Simulated status failure", file=sys.stderr)
    raise SystemExit(72)
if os.environ.get("MACP_TEST_GIT_FAIL") == "config" and args[0] == "config":
    print("Simulated config failure", file=sys.stderr)
    raise SystemExit(74)
if args == ["rev-parse", "--show-toplevel"]:
    print(state.get("top", str(target)))
elif args in (["rev-parse", "--absolute-git-dir"], ["rev-parse", "--git-common-dir"]):
    print(target / ".git")
elif args == ["remote", "get-url", "--all", "upstream"]:
    print(state["url"])
elif args == ["config", "--name-only", "--list", "--includes"]:
    print("\n".join(state.get("config_names", ["remote.upstream.url"])))
elif args == ["rev-parse", "--verify", "HEAD"]:
    print(state["head"])
elif args == ["rev-parse", "--is-shallow-repository"]:
    print(str(state.get("shallow", False)).lower())
elif args == ["rev-parse", "--verify", "refs/heads/chatdev1.0"]:
    if "chatdev1.0" not in state:
        print("Missing branch", file=sys.stderr)
        raise SystemExit(128)
    print(state["chatdev1.0"])
elif args[0] == "status":
    if state.get("dirty"):
        print("?? local-work.txt")
elif args[0] == "checkout":
    state["head"] = args[-1]
    if args[1] == "-b":
        state[args[2]] = args[-1]
    state_file.write_text(json.dumps(state), encoding="utf-8")
else:
    raise SystemExit("Unexpected Git invocation: " + repr(args))
'''


@pytest.fixture
def bootstrap_fixture(tmp_path: Path) -> tuple[Path, dict[str, str], Path]:
    """Copy the script to an isolated project and intercept every Git call."""
    project = tmp_path / "fixture project"
    (project / "scripts").mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts" / "bootstrap_references.ps1", project / "scripts" / "bootstrap_references.ps1")
    (project / ".git").mkdir()
    (project / ".git" / "config").write_text("Original project remote sentinel\n", encoding="utf-8")
    tool_directory = tmp_path / "fake tools"
    tool_directory.mkdir()
    fake = tool_directory / "fake_git.py"
    fake.write_text(textwrap.dedent(FAKE_GIT), encoding="utf-8")
    if os.name == "nt":
        launcher = tool_directory / "git.cmd"
        launcher.write_text(f'@"{sys.executable}" "{fake}" %*\n', encoding="utf-8")
    else:
        launcher = tool_directory / "git"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
    log = tmp_path / "git-calls.jsonl"
    environment = os.environ.copy()
    environment["PATH"] = str(tool_directory) + os.pathsep + environment["PATH"]
    environment["MACP_TEST_GIT_LOG"] = str(log)
    for key in list(environment):
        if key.startswith("GIT_"):
            environment.pop(key)
    return project, environment, log


def run_bootstrap(project: Path, environment: dict[str, str], verify: bool = True) -> subprocess.CompletedProcess[str]:
    command = [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(project / "scripts" / "bootstrap_references.ps1")]
    if verify:
        command.append("-VerifyOnly")
    return subprocess.run(command, cwd=project, env=environment, capture_output=True, text=True, timeout=90, check=False)


def make_existing(project: Path) -> None:
    """Create seven clean fake independent repositories at the official pins."""
    for name, (repository, commit) in PINS.items():
        git_directory = project / ".local-upstreams" / name / ".git"
        git_directory.mkdir(parents=True)
        state = {"url": f"https://github.com/{repository}.git", "head": commit}
        if name == "chatdev1":
            state["chatdev1.0"] = commit
        (git_directory / "fake-state.json").write_text(json.dumps(state), encoding="utf-8")


def git_calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_verify_missing_references_creates_nothing(bootstrap_fixture) -> None:
    project, environment, log = bootstrap_fixture
    result = run_bootstrap(project, environment)
    assert result.returncode == 1
    assert "Missing reference clones" in result.stderr
    assert not (project / ".local-upstreams").exists()
    assert not any("clone" in call for call in git_calls(log))


def test_verify_existing_clones_is_read_only(bootstrap_fixture) -> None:
    project, environment, log = bootstrap_fixture
    make_existing(project)
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    result = run_bootstrap(project, environment)
    assert result.returncode == 0, result.stderr
    assert "All seven" in result.stdout
    assert before == {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    assert all("--no-optional-locks" in call for call in git_calls(log))
    assert not any(operation in call for call in git_calls(log) for operation in ("clone", "checkout", "fetch", "reset", "push"))


@pytest.mark.parametrize("change,message", [
    ({"head": "0" * 40}, "Pinned commit mismatch"),
    ({"url": "https://example.invalid/wrong.git"}, "Unexpected upstream URL"),
    ({"dirty": True}, "not clean"),
    ({"shallow": True}, "Full-history clone required"),
    ({"top": ".."}, "independent Git root"),
])
def test_existing_mismatch_is_never_overwritten(bootstrap_fixture, change, message) -> None:
    project, environment, log = bootstrap_fixture
    make_existing(project)
    state_path = project / ".local-upstreams" / "evoagentx" / ".git" / "fake-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update(change)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    before = state_path.read_bytes()
    result = run_bootstrap(project, environment, verify=False)
    assert result.returncode == 1
    assert message in result.stderr
    assert state_path.read_bytes() == before
    assert not any(operation in call for call in git_calls(log) for operation in ("clone", "checkout", "fetch", "reset"))


def test_bootstrap_clones_full_history_and_keeps_project_remote(bootstrap_fixture) -> None:
    project, environment, log = bootstrap_fixture
    result = run_bootstrap(project, environment, verify=False)
    assert result.returncode == 0, result.stderr
    calls = git_calls(log)
    clones = [call for call in calls if "clone" in call]
    assert len(clones) == 7
    for call, (name, (repository, _)) in zip(clones, PINS.items(), strict=True):
        assert call[-2] == f"https://github.com/{repository}.git"
        assert Path(call[-1]) == project / ".local-upstreams" / name
        assert call[call.index("clone") + 1:call.index("clone") + 4] == ["--origin", "upstream", "--no-checkout"]
        assert not any(argument.startswith(("--depth", "--filter", "--single-branch")) for argument in call)
    branch_state = json.loads((project / ".local-upstreams" / "chatdev1" / ".git" / "fake-state.json").read_text(encoding="utf-8"))
    assert branch_state["chatdev1.0"] == PINS["chatdev1"][1]
    assert (project / ".git" / "config").read_text(encoding="utf-8") == "Original project remote sentinel\n"
    assert not any("fetch" in call or "reset" in call or "push" in call for call in calls)


@pytest.mark.parametrize("config_key", [
    "extensions.partialclone",
    "remote.upstream.promisor",
    "remote.upstream.partialclonefilter",
])
@pytest.mark.parametrize("verify", [False, True])
def test_partial_clone_config_is_rejected_before_object_reads(bootstrap_fixture, config_key: str, verify: bool) -> None:
    project, environment, log = bootstrap_fixture
    make_existing(project)
    state_path = project / ".local-upstreams" / "evoagentx" / ".git" / "fake-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["config_names"] = ["remote.upstream.url", config_key]
    state_path.write_text(json.dumps(state), encoding="utf-8")
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    result = run_bootstrap(project, environment, verify=verify)
    assert result.returncode == 1
    assert "Full-history non-partial clone required" in result.stderr
    assert before == {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    calls = git_calls(log)
    assert any(call[-4:] == ["config", "--name-only", "--list", "--includes"] for call in calls)
    assert not any("HEAD" in call for call in calls)
    assert not any(operation in call for call in calls for operation in ("status", "clone", "checkout", "fetch", "reset"))


def test_invalid_existing_clone_blocks_earlier_missing_clone(bootstrap_fixture) -> None:
    project, environment, log = bootstrap_fixture
    make_existing(project)
    shutil.rmtree(project / ".local-upstreams" / "evoagentx")
    state_path = project / ".local-upstreams" / "aflow" / ".git" / "fake-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["dirty"] = True
    state_path.write_text(json.dumps(state), encoding="utf-8")
    result = run_bootstrap(project, environment, verify=False)
    assert result.returncode == 1
    assert "not clean" in result.stderr
    assert not (project / ".local-upstreams" / "evoagentx").exists()
    assert not any("clone" in call for call in git_calls(log))


def test_chatdev_one_requires_pinned_local_branch(bootstrap_fixture) -> None:
    project, environment, _ = bootstrap_fixture
    make_existing(project)
    state_path = project / ".local-upstreams" / "chatdev1" / ".git" / "fake-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["chatdev1.0"] = "0" * 40
    state_path.write_text(json.dumps(state), encoding="utf-8")
    result = run_bootstrap(project, environment)
    assert result.returncode == 1
    assert "Pinned local branch mismatch" in result.stderr


@pytest.mark.parametrize("failure", ["clone", "status", "config"])
def test_git_nonzero_exit_fails_bootstrap(bootstrap_fixture, failure: str) -> None:
    project, environment, _ = bootstrap_fixture
    if failure != "clone":
        make_existing(project)
    environment["MACP_TEST_GIT_FAIL"] = failure
    result = run_bootstrap(project, environment, verify=failure != "clone")
    assert result.returncode == 1
    assert "Git failed (exit 7" in result.stderr


def test_existing_non_repository_and_git_location_override_are_rejected(bootstrap_fixture) -> None:
    project, environment, log = bootstrap_fixture
    (project / ".local-upstreams" / "evoagentx").mkdir(parents=True)
    result = run_bootstrap(project, environment, verify=False)
    assert result.returncode == 1
    assert "independent clone" in result.stderr
    assert not any("clone" in call for call in git_calls(log))
    environment["GIT_DIR"] = str(project / ".git")
    result = run_bootstrap(project, environment)
    assert result.returncode == 1
    assert "Git location override" in result.stderr


def test_linked_reference_root_is_rejected(bootstrap_fixture, tmp_path: Path) -> None:
    project, environment, log = bootstrap_fixture
    outside = tmp_path / "outside"
    outside.mkdir()
    target = project / ".local-upstreams"
    if os.name == "nt":
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(target), str(outside)], capture_output=True, text=True, check=False)
        if result.returncode != 0:
            pytest.skip("Junction creation is unavailable")
    else:
        target.symlink_to(outside, target_is_directory=True)
    result = run_bootstrap(project, environment, verify=False)
    assert result.returncode == 1
    assert "symbolic link or junction" in result.stderr
    assert not list(outside.iterdir())
    assert not git_calls(log)


@pytest.mark.skipif(REAL_GIT is None, reason="Git is unavailable")
@pytest.mark.parametrize("mismatch", ["commit", "url"])
def test_real_git_existing_clone_is_checked_without_mutation(bootstrap_fixture, mismatch: str) -> None:
    """Use a real local repository; mismatched pins must never trigger a fetch."""
    project, environment, log = bootstrap_fixture
    environment["PATH"] = os.environ["PATH"]
    target = project / ".local-upstreams" / "evoagentx"
    target.parent.mkdir()

    def local_git(*args: str) -> None:
        result = subprocess.run(
            [REAL_GIT, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", *args],
            cwd=project.parent, env=environment, capture_output=True, text=True,
            timeout=15, check=False,
        )
        assert result.returncode == 0, result.stderr

    local_git("init", str(target))
    (target / "fixture.txt").write_text("Offline source fixture.\n", encoding="utf-8")
    local_git("-C", str(target), "add", "--", "fixture.txt")
    local_git(
        "-C", str(target), "-c", "user.name=MACP Offline Fixture",
        "-c", "user.email=macp-fixture@example.invalid", "commit", "-m", "Offline fixture",
    )
    url = "https://github.com/EvoAgentX/EvoAgentX.git" if mismatch == "commit" else "https://example.invalid/other.git"
    local_git("-C", str(target), "remote", "add", "upstream", url)
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    result = run_bootstrap(project, environment)
    assert result.returncode == 1
    message = "Pinned commit mismatch" if mismatch == "commit" else "Unexpected upstream URL"
    assert message in result.stderr
    assert before == {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    assert not log.exists(), "The real-Git test must not invoke the fake executable."


@pytest.mark.skipif(REAL_GIT is None, reason="Git is unavailable")
@pytest.mark.parametrize("config_entry", [
    "[extensions]\npartialClone = upstream\n",
    "[remote \"upstream\"]\npromisor = true\n",
    "[remote \"upstream\"]\npartialCloneFilter = blob:none\n",
])
def test_real_git_included_partial_config_is_rejected_without_mutation(bootstrap_fixture, tmp_path: Path, config_entry: str) -> None:
    """Reject effective include keys before status, without any remote access."""
    project, environment, log = bootstrap_fixture
    environment["PATH"] = os.environ["PATH"]
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    environment["GIT_CONFIG_GLOBAL"] = os.devnull
    target = project / ".local-upstreams" / "evoagentx"
    target.parent.mkdir()

    def local_git(*args: str) -> None:
        result = subprocess.run(
            [REAL_GIT, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", *args],
            cwd=project.parent, env=environment, capture_output=True, text=True,
            timeout=15, check=False,
        )
        assert result.returncode == 0, result.stderr

    local_git("init", str(target))
    (target / "fixture.txt").write_text("Offline partial-config fixture.\n", encoding="utf-8")
    local_git("-C", str(target), "add", "--", "fixture.txt")
    local_git(
        "-C", str(target), "-c", "user.name=MACP Offline Fixture",
        "-c", "user.email=macp-fixture@example.invalid", "commit", "-m", "Offline fixture",
    )
    local_git("-C", str(target), "remote", "add", "upstream", "https://github.com/EvoAgentX/EvoAgentX.git")
    local_git("-C", str(target), "config", "core.repositoryformatversion", "1")
    included = target / ".git" / "included-config"
    included.write_text(config_entry + "[fixture]\nsecret = sensitive-sentinel\n", encoding="utf-8")
    local_git("-C", str(target), "config", "include.path", str(included))
    trace = tmp_path / "real-git-trace.txt"
    environment["GIT_TRACE"] = str(trace)
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    result = run_bootstrap(project, environment)
    assert result.returncode == 1
    assert "Full-history non-partial clone required" in result.stderr
    assert "sensitive-sentinel" not in result.stdout + result.stderr
    assert before == {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    calls = trace.read_text(encoding="utf-8")
    assert "config --name-only --list --includes" in calls
    assert " status " not in calls
    assert "rev-parse --verify HEAD" not in calls
    assert " fetch " not in calls
    assert not log.exists(), "The real-Git test must not invoke the fake executable."
