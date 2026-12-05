"""Skills name MCP tools as plain text; check those names exist, so a rename can't silently strand a skill."""

import re
from pathlib import Path

from anki_mcp import server

ROOT = Path(__file__).resolve().parent.parent
TOOLS = {"anki": {t.name for t in server.mcp._tool_manager.list_tools()}}


def test_skills_only_name_tools_that_exist():
    for skill in (ROOT / ".claude" / "skills").glob("*/SKILL.md"):
        for srv, tool in re.findall(r"mcp__(\w+?)__(\w+)", skill.read_text()):
            assert tool in TOOLS.get(srv, ()), f"{skill.parent.name} names mcp__{srv}__{tool}, which doesn't exist"
