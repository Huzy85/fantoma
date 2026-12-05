"""Every MCP tool tells the client what it does to the world and what each argument means."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("mcp")

from fantoma import mcp_server


STEP_TOOLS = ("fantoma_open", "fantoma_snapshot", "fantoma_act", "fantoma_close")


def _size(tool) -> int:
    """What a client is sent for one tool: name, title, description, hints and schemas."""
    return len(json.dumps(tool.model_dump(exclude_none=True)))


def _tools():
    # Run in a separate thread: a sync Playwright session left open by an
    # earlier test keeps an event loop running in the main thread, and
    # asyncio.run() refuses to start inside one.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, mcp_server.mcp.list_tools()).result()


def test_every_tool_has_annotations_and_argument_descriptions():
    tools = _tools()
    assert {t.name for t in tools} == {"fantoma_run", "fantoma_login", "fantoma_extract", "fantoma_read", "fantoma_health",
                                       *STEP_TOOLS}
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


def test_tool_descriptions_stay_inside_the_budget():
    """Every request an agent makes carries all nine tools. The five older
    ones measured 8,984 characters on this count at 0.13.2; the four step
    tools may add 3,100."""
    sizes = {t.name: _size(t) for t in _tools()}
    assert sum(sizes[name] for name in STEP_TOOLS) <= 3100, sizes
    assert sum(sizes.values()) <= 12200, sizes


def test_step_tool_hints_match_behaviour():
    hints = {t.name: t.annotations for t in _tools()}
    assert hints["fantoma_snapshot"].readOnlyHint
    assert not hints["fantoma_act"].readOnlyHint and hints["fantoma_act"].destructiveHint
    assert not hints["fantoma_open"].readOnlyHint and not hints["fantoma_close"].readOnlyHint


def test_instructions_name_the_step_tools():
    text = mcp_server.mcp.instructions or ""
    assert "fantoma_open" in text and "fantoma_act" in text


def test_no_tool_runs_page_scripts():
    for t in _tools():
        assert "evaluate" not in json.dumps(t.model_dump(exclude_none=True)).lower(), t.name
