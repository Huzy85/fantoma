"""Every MCP tool tells the client what it does to the world and what each argument means."""
import asyncio

import pytest

pytest.importorskip("mcp")

from fantoma import mcp_server


def _tools():
    return asyncio.run(mcp_server.mcp.list_tools())


def test_every_tool_has_annotations_and_argument_descriptions():
    tools = _tools()
    assert {t.name for t in tools} == {"fantoma_run", "fantoma_login", "fantoma_extract", "fantoma_read", "fantoma_health"}
    for t in tools:
        assert t.annotations is not None, t.name
        for arg, spec in t.inputSchema.get("properties", {}).items():
            assert spec.get("description"), f"{t.name}.{arg} has no description"


def test_read_only_hints_match_behaviour():
    hints = {t.name: t.annotations for t in _tools()}
    assert hints["fantoma_read"].readOnlyHint and hints["fantoma_extract"].readOnlyHint and hints["fantoma_health"].readOnlyHint
    assert not hints["fantoma_run"].readOnlyHint and hints["fantoma_run"].destructiveHint
    assert not hints["fantoma_login"].readOnlyHint


def test_server_instructions_warn_about_untrusted_page_text():
    assert "untrusted" in (mcp_server.mcp.instructions or "")
