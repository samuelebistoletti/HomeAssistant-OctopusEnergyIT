"""The agent workflows: their hashed lock and what the agent may run."""

from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).parent.parent
_PIN = re.compile(r"^([A-Za-z0-9_.-]+)==(\S+)", re.MULTILINE)


def _pins(text: str) -> dict[str, str]:
    return {
        name.lower().replace("_", "-"): version for name, version in _PIN.findall(text)
    }


def test_the_lock_has_the_pinned_versions_and_only_hashed_packages():
    """Else the agent jobs would test with other versions than the Tests job.

    After a change of a pin: ``bash scripts/update-agent-lock``.
    """
    wanted = _pins((ROOT / "requirements_test.txt").read_text())
    wanted["ruff"] = _pins((ROOT / "requirements.txt").read_text())["ruff"]
    lock = (ROOT / "requirements_agent.lock").read_text()
    locked = _pins(lock)

    assert {name: locked.get(name) for name in wanted} == wanted
    for block in re.split(r"\n(?=[A-Za-z0-9])", lock.strip()):
        assert "--hash=sha256:" in block, block.splitlines()[0]


def test_the_agent_jobs_install_only_from_the_lock():
    workflow = (ROOT / ".github" / "workflows" / "claude.yaml").read_text()
    installs = [line.strip() for line in workflow.splitlines() if "pip install" in line]
    # Quoted: ": " inside a plain YAML value would end it.
    command = (
        "pip install --require-hashes --only-binary=:all: -r requirements_agent.lock"
    )
    assert installs == [f'run: "{command}"'] * 2


def test_the_agent_has_read_only_git_and_a_strict_list():
    """`git push`, `fetch` and `rebase` take options that run any command."""
    workflow = (ROOT / ".github" / "workflows" / "claude.yaml").read_text()
    allowed = re.findall(r'--allowedTools "([^"]+)"', workflow)
    denied = re.findall(r'--disallowedTools "([^"]+)"', workflow)
    assert len(allowed) == len(denied) == 2
    # Without it a command outside the list is reviewed, not refused.
    assert workflow.count("--permission-mode acceptEdits") == 2
    for tools in allowed:
        git = {tool for tool in tools.split(",") if tool.startswith("Bash(git")}
        assert git == {
            "Bash(git status:*)",
            "Bash(git diff:*)",
            "Bash(git log:*)",
            "Bash(git show:*)",
        }
    for tools in denied:
        assert {"Bash(git push:*)", "Bash(git fetch:*)", "Bash(git rebase:*)"} <= set(
            tools.split(",")
        )
