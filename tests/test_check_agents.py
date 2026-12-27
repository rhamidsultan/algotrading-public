"""The checking agents (.claude/agents, /check-change): the files are valid, agree with each other, and keep their limits."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
AGENTS = {p.stem: p.read_text(encoding="utf-8") for p in (ROOT / ".claude" / "agents").glob("*.md")}


def _head(name):
    return yaml.safe_load(AGENTS[name].split("---")[1])


def test_every_agent_has_a_valid_header():
    for name in AGENTS:
        h = _head(name)
        assert h["name"] == name and h["description"] and h["tools"], name


def test_only_the_tester_can_write_and_the_designer_cannot_run_anything():
    tools = {n: {t.strip() for t in _head(n)["tools"].split(",")} for n in AGENTS}
    assert {n for n, t in tools.items() if t & {"Write", "Edit"}} == {"tester"}
    assert "Bash" not in tools["test-designer"]


def test_the_command_names_agents_and_files_that_exist():
    text = (ROOT / ".claude" / "commands" / "check-change.md").read_text(encoding="utf-8")
    for name in ("functional-reviewer", "test-designer", "tester"):
        assert f"`{name}`" in text and name in AGENTS
        assert "docs/TEST_CONDITIONS.md" in AGENTS[name] and "docs/changes/" in AGENTS[name]
    assert (ROOT / "docs" / "TEST_CONDITIONS.md").exists() and (ROOT / "docs" / "changes" / "README.md").exists()


def test_the_conditions_the_designer_must_cover_are_there():
    headings = set(re.findall(r"^## (.+)$", (ROOT / "docs" / "TEST_CONDITIONS.md").read_text(encoding="utf-8"), re.M))
    assert {"Time", "Prices", "Zerodha", "Restarts", "Money", "Screen"} <= headings
