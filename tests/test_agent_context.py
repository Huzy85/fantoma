# tests/test_agent_context.py
"""What the task-running agent is shown and remembers from step to step.

Each test pins one thing a real run failed on (shop and forum trial,
2026-12-08): paging controls cut from the list, no record of earlier actions,
facts lost on leaving a page, runs stopped after two scrolls, the real date
printed under a task that states its own, a question failed because a quoted
word was not on the final page, https typed on an http site, a look-up refused
DONE because "order" is also a verb, and a grid labelled with CSS text.
"""
import datetime
import re
import os
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from fantoma.dom.accessibility import (
    AccessibilityExtractor, format_scroll_hints, is_paging_control, prune_elements,
)
from fantoma.navigator import (
    Navigator, _page_digest, _parse_actions, _requires_state_change,
    _same_site_scheme, _short_url,
)
from fantoma.planner import Subtask
from fantoma.prompt_parts import note_task, today_line
from fantoma.state_tracker import StateTracker
from fantoma.task_spec import TaskSpec, verify_outcome


# ── paging controls ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["Next", "Previous", "Page 2", "3", "Page Next",
                                  "Load more", "Next »", "older", "Show more"])
def test_paging_names_recognised(name):
    assert is_paging_control({"role": "link", "name": name})


@pytest.mark.parametrize("role,name", [
    ("link", "Next day delivery"), ("link", "Last orders"), ("textbox", "Next"),
    ("link", "More information about us"), ("link", "12345 Main Street"),
    ("link", ""),
])
def test_other_names_are_not_paging(role, name):
    assert not is_paging_control({"role": role, "name": name})


def test_paging_controls_survive_the_cut():
    """A 10-row order list with the pager at the bottom: the pager ranked
    below 20 other controls and the model never learned there was a page 2."""
    els = [{"role": "link", "name": f"View Order {i}"} for i in range(40)]
    els += [{"role": "link", "name": "Page 2"}, {"role": "link", "name": "Next"}]
    kept = prune_elements(els, task="count my orders", max_elements=20)
    names = [e["name"] for e in kept]
    assert len(kept) == 20
    assert "Page 2" in names and "Next" in names


def test_cut_unchanged_when_no_paging_controls():
    els = [{"role": "link", "name": f"Item {i}"} for i in range(40)]
    assert prune_elements(els, task="", max_elements=20) == els[:20]


def test_scroll_hint_does_not_send_the_model_scrolling():
    above, below = format_scroll_hints(
        {"pixels_above": 500, "pixels_below": 1600, "pages_above": 0.5, "pages_below": 1.7})
    assert "1600 pixels below" in below and "500 pixels above" in above
    assert "scroll" not in below and "scroll" not in above


def test_describe_names_the_element_and_its_item():
    ext = AccessibilityExtractor()
    with patch.object(ext, "_element", return_value={
            "role": "button", "name": "Reorder", "_context": "000000170"}):
        assert ext.describe(3) == 'button "Reorder" (in: 000000170)'
    with patch.object(ext, "_element", return_value=None), \
            patch.object(ext, "signature", return_value=("link", "Next")):
        assert ext.describe(3) == 'link "Next"'
    with patch.object(ext, "_element", return_value=None), \
            patch.object(ext, "signature", return_value=None):
        assert ext.describe(3) == ""


# ── small helpers ────────────────────────────────────────────────────────────

def test_note_is_parsed_with_and_without_quotes():
    assert _parse_actions('NOTE "page 1: 3 complete, $120"') == [
        ("note", {"text": "page 1: 3 complete, $120"})]
    assert _parse_actions("NOTE: page 2 has 4 complete\nCLICK [7]") == [
        ("note", {"text": "page 2 has 4 complete"}), ("click", {"element_id": 7})]
    assert _parse_actions('NOTE ""\nDONE') == [("done", {})]


@pytest.mark.parametrize("text,needs_action", [
    ("Find my latest order and tell me its total", False),
    ("What is the newest post in the books forum?", False),
    ("Read the reply from the manager", False),
    ("Which filter set is on this page?", False),
    ("Order the cheapest one", True),
    ("Open the thread and post a reply", True),
    ("Go to the product page, then order it", True),
    ("Please reply to the first comment", True),
    ("Add the blue shirt to the cart", True),
])
def test_noun_uses_do_not_demand_an_action(text, needs_action):
    assert _requires_state_change(text) is needs_action


def test_https_on_an_http_site_keeps_the_sites_scheme():
    cur = "http://localhost:7770/account"
    assert _same_site_scheme("https://localhost:7770/orders?p=2", cur) == \
        "http://localhost:7770/orders?p=2"
    assert _same_site_scheme("http://localhost:7770/x", cur) == "http://localhost:7770/x"
    # another host, or another port, is another site: left as written
    assert _same_site_scheme("https://example.com/x", cur) == "https://example.com/x"
    assert _same_site_scheme("https://localhost:9999/x", cur) == "https://localhost:9999/x"
    assert _same_site_scheme("not a url", cur) == "not a url"


def test_digest_keeps_words_and_drops_controls():
    content = ("Page: My Orders\nURL: http://x/y\n\nPage content:\n"
               "  (h1) My Orders\n  000000170 5/17/23 $365.42 Canceled\n"
               "  link: View Order\n  button: Reorder\n  Items 1 to 10 of 37 total\n")
    out = _page_digest(content, 3000)
    assert "000000170 5/17/23 $365.42 Canceled" in out
    assert "Items 1 to 10 of 37 total" in out
    assert "View Order" not in out and "Reorder" not in out and "URL:" not in out


def test_digest_is_capped_at_a_line_end_and_says_so():
    content = "Page content:\n" + "\n".join(f"row {i} " + "x" * 40 for i in range(200))
    out = _page_digest(content, 500)
    assert len(out) < 620 and "the page has more text: this is part 1 of" in out
    assert out.endswith("SCROLL down shows the next part)")
    assert _page_digest("", 500) == "" and _page_digest(content, 0) == ""
    assert _page_digest(MagicMock(), 500) == ""


def test_short_url():
    assert _short_url("http://localhost:7770/sales/order/history/?p=2") == \
        "/sales/order/history/?p=2"
    assert len(_short_url("http://x/" + "a" * 300)) == 90


# ── the task's own date ──────────────────────────────────────────────────────

def test_today_line_is_silent_when_the_task_states_the_date():
    try:
        assert note_task("Today is June 12, 2023. How many orders last month?") is True
        assert today_line() == ""
        # an explicit date is still formatted
        assert today_line(datetime.date(2026, 11, 6)) == "Today is Friday 2026-11-06."
        assert note_task("How many orders did I place last month?") is False
        assert today_line().startswith("Today is ")
    finally:
        note_task("")


# ── checking the outcome ─────────────────────────────────────────────────────

def test_a_question_is_not_failed_for_a_word_missing_from_the_last_page():
    spec = TaskSpec(raw="", action="", target="order_count", confident=True)
    ok, why = verify_outcome(spec, "http://x/orders", "My Orders\n000000170 Complete")
    assert ok is True and "cannot be judged" in why
    spec = TaskSpec(raw="", action="extract", target="amount", confident=True)
    assert verify_outcome(spec, "http://x/orders", "My Orders")[0] is True


def test_a_search_is_still_checked_against_the_last_page():
    spec = TaskSpec(raw="", action="search", target="blue kettle", confident=True)
    assert verify_outcome(spec, "http://x/s", "Results for red toaster")[0] is False
    assert verify_outcome(spec, "http://x/s", "Results for Blue Kettle")[0] is True


# ── the step loop ────────────────────────────────────────────────────────────

def _rig(content="Page content:\n  (h1) Orders\n  000000170 5/17/23 $365.42 Canceled\n"):
    state = {"url": "http://shop.test/orders"}
    page = MagicMock()
    type(page).url = PropertyMock(side_effect=lambda: state["url"])
    page.title.return_value = "Orders"
    fantoma = MagicMock()
    fantoma._engine.get_page.return_value = page
    fantoma._dom.extract.return_value = '[0] link "Page 2"'
    fantoma._dom.extract_content.return_value = content
    fantoma._dom.signature.return_value = ("link", "Page 2")
    fantoma._dom.describe.return_value = 'link "Page 2"'
    fantoma.config.extraction.agent_max_elements = 60
    fantoma.config.extraction.agent_page_text = 3000
    fantoma.click.return_value = {"success": True, "state": {}}
    fantoma.scroll.return_value = {"success": True, "state": {}}

    def navigate(url=None):
        state["url"] = url
        return {"success": True, "state": {"url": url}}
    fantoma.navigate.side_effect = navigate
    return fantoma, state


def _run(fantoma, replies, subtask=None, max_steps=10, **kw):
    llm = MagicMock()
    llm.chat.side_effect = list(replies)
    nav = Navigator()
    with patch("fantoma.navigator.aria_snapshot", return_value={}), \
            patch("fantoma.navigator.aria_diff", return_value=""), \
            patch("fantoma.navigator.classify_blocker", return_value=None), \
            patch("fantoma.navigator.page_to_markdown",
                  return_value={"markdown": "page words", "title": "Orders"}):
        result = nav.execute(subtask or Subtask("count the complete orders", "find", "done"),
                             fantoma, llm, StateTracker(), max_steps=max_steps, **kw)
    prompts = [c.args[0][-1]["content"] for c in llm.chat.call_args_list]
    return result, prompts


def test_step_prompt_carries_the_page_words_and_a_longer_list():
    fantoma, _ = _rig()
    _, prompts = _run(fantoma, ["DONE", "answer"])
    assert "Content:\n(h1) Orders\n000000170 5/17/23 $365.42 Canceled" in prompts[0]
    kw = fantoma._dom.extract.call_args.kwargs
    assert kw["max_elements"] == 60 and kw["dom_order"] is True


def test_notes_and_actions_are_shown_on_later_steps_and_reach_the_answer():
    fantoma, _ = _rig()
    history, notes = [], []
    _, prompts = _run(
        fantoma,
        ['NOTE "page 1: 3 complete, $120.00"\nNAVIGATE http://shop.test/orders?p=2',
         "DONE", "the answer"],
        history=history, notes=notes)
    assert notes == ["page 1: 3 complete, $120.00"]
    assert len(history) == 1 and history[0].startswith("NAVIGATE http://shop.test/orders?p=2")
    assert "now on /orders?p=2" in history[0]
    # first step: nothing to show yet
    assert "Notes you took" not in prompts[0] and "Actions so far" not in prompts[0]
    # second step: both, ahead of the page
    assert "Notes you took:\n- page 1: 3 complete, $120.00" in prompts[1]
    assert "Actions so far:\n1. NAVIGATE" in prompts[1]
    assert prompts[1].index("Actions so far") < prompts[1].index("Page (")
    # the answer is written from the notes as well as the last page
    assert "page 1: 3 complete, $120.00" in prompts[2]


def test_the_same_lists_carry_into_the_next_subtask():
    fantoma, _ = _rig()
    history, notes = [], []
    _run(fantoma, ['NOTE "first fact"\nNAVIGATE http://shop.test/a', "DONE", "x"],
         history=history, notes=notes)
    _, prompts = _run(fantoma, ["DONE", "x"], history=history, notes=notes)
    assert "- first fact" in prompts[0] and "1. NAVIGATE http://shop.test/a" in prompts[0]


def test_a_repeated_note_is_not_stored_twice():
    fantoma, _ = _rig()
    notes = []
    _, prompts = _run(fantoma, ['NOTE "same"', 'NOTE "same"', "DONE", "x"], notes=notes)
    assert notes == ["same"]
    assert "already saved" in prompts[2]


def test_https_typed_on_an_http_site_is_corrected_before_loading():
    fantoma, state = _rig()
    _run(fantoma, ["NAVIGATE https://shop.test/orders?p=2", "DONE", "x"])
    assert state["url"] == "http://shop.test/orders?p=2"


def test_first_stall_is_a_warning_and_the_second_a_stop():
    """Two scrolls on a page that does not grow used to end the run."""
    fantoma, _ = _rig()
    result, prompts = _run(
        fantoma, ["SCROLL down"] * 8 + ["x"], max_steps=10)
    assert result.status == "stagnant"
    warned = [i for i, p in enumerate(prompts) if "STUCK: scrolling" in p]
    assert len(warned) == 1                    # said once
    assert warned[0] < len(prompts) - 2        # and the run went on after it
    assert fantoma.scroll.call_count > 2       # past the old two-scroll stop


def test_a_note_alone_is_acknowledged_and_a_restated_note_replaces_the_old():
    fantoma, _ = _rig()
    notes = []
    _, prompts = _run(
        fantoma,
        ['NOTE "complete orders on this page: 180 $65.32, 166 $17.99, 161 $762.18"',
         'NOTE "complete orders on page: 180 $65.32, 166 $17.99, 161 $762.18, 157 $185.32"',
         "DONE", "x"], notes=notes)
    assert notes == ["complete orders on page: 180 $65.32, 166 $17.99, 161 $762.18, 157 $185.32"]
    assert "Note saved" in prompts[1] and "already saved" in prompts[2]


def test_nothing_but_notes_is_a_stall():
    fantoma, _ = _rig()
    replies = [f'NOTE "fact number {i} is {i * 7919}"' for i in range(12)] + ["x"]
    result, prompts = _run(fantoma, replies, max_steps=12)
    assert result.status == "stagnant" and len(prompts) < 12


def test_the_reply_has_room_for_a_note_and_an_action():
    fantoma, _ = _rig()
    llm = MagicMock()
    llm.chat.side_effect = ["DONE", "x"]
    with patch("fantoma.navigator.aria_snapshot", return_value={}), \
            patch("fantoma.navigator.aria_diff", return_value=""), \
            patch("fantoma.navigator.classify_blocker", return_value=None), \
            patch("fantoma.navigator.page_to_markdown",
                  return_value={"markdown": "w", "title": "t"}):
        Navigator().execute(Subtask("read it", "find", "done"), fantoma, llm,
                            StateTracker(), max_steps=3)
    assert llm.chat.call_args_list[0].kwargs["max_tokens"] >= 600


def test_the_same_action_onto_new_addresses_is_not_a_loop():
    t = StateTracker()
    for i in range(1, 6):
        t.add(f"http://x/orders?p={i}", f"rows {i}", "click[link:Next]() -> OK")
    assert t.is_cycling() is False and t.should_stop() == (False, "")
    t = StateTracker()
    for i in range(4):
        t.add("http://x/orders", f"rows {i}", "click[link:Next]() -> OK")
    assert t.is_cycling() is True


# ── row labels, in a real browser ────────────────────────────────────────────

class TestRowLabelIgnoresStyleBlocks:
    """A picture link holding a <style> block gave every button in the grid
    the label "(in: .product-image-container-71337 { width: 240px; })", and
    the click was refused because a person's view of the row has no such text."""

    HTML = """<ol>
    <li class="item"><a href="/p/1"><span><style>.pic-1 { width: 240px; }</style>
      <img src="data:," alt=""></span></a>
      <strong class="product-name"><a href="/p/1">Laundry Pacs, 81 Count</a></strong>
      <button>Add to Wish List</button></li>
    <li class="item"><a href="/p/2"><span><style>.pic-2 { width: 240px; }</style>
      <img src="data:," alt=""></span></a>
      <strong class="product-name"><a href="/p/2">Orchid Candle</a></strong>
      <button>Add to Wish List</button></li>
    </ol>"""

    def test_label_is_the_product_name(self):
        from fantoma.dom.refs import _CONTEXT_JS
        from fantoma.dom.rows import ROW_LABELS_JS
        sync_api = pytest.importorskip("playwright.sync_api")
        exe = os.environ.get("FANTOMA_TEST_CHROMIUM") or "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"
        pw = browser = None
        try:
            pw = sync_api.sync_playwright().start()
            browser = pw.chromium.launch(**({"executable_path": exe} if os.path.exists(exe) else {}))
        except Exception as e:
            if pw:
                pw.stop()
            pytest.skip(f"no Chromium: {e}")
        try:
            page = browser.new_page()
            page.set_content(self.HTML)
            buttons = page.get_by_role("button", name="Add to Wish List", exact=True)
            labels = buttons.evaluate_all(ROW_LABELS_JS)
            assert labels == ["Laundry Pacs, 81 Count", "Orchid Candle"]
            # and the label is found again in the row when the number is used
            assert buttons.nth(0).evaluate(_CONTEXT_JS, labels[0]) is True
            assert buttons.nth(1).evaluate(_CONTEXT_JS, labels[0]) is False
        finally:
            browser.close()
            pw.stop()


# ── Quote marks inside a name ────────────────────────────────

def test_a_name_with_quote_marks_is_read_whole():
    from fantoma.dom.accessibility import _parse_aria_line
    got = _parse_aria_line('- heading "Project seeks donations: \\"The need is great\\"" [level=1]')
    assert got["name"] == 'Project seeks donations: "The need is great"'
    assert got["level"] == "1"
    got = _parse_aria_line('- link "He said \\"hi\\" to C:\\\\temp":')
    assert got == {"role": "link", "name": 'He said "hi" to C:\\temp'}


def test_a_field_named_with_quote_marks_keeps_its_value():
    from fantoma.dom.accessibility import _parse_aria_line
    got = _parse_aria_line('- textbox "The \\"big\\" box": a "q" b')
    assert got["name"] == 'The "big" box'
    assert got["value"] == 'a "q" b'


def test_plain_names_are_untouched():
    from fantoma.dom.page_reads import plain_name
    assert plain_name("Add to cart") == "Add to cart"
    assert plain_name("") == ""
    assert plain_name(None) == ""
    assert plain_name('bad \\q escape') == "bad q escape"


def test_change_report_reads_a_quoted_name_whole():
    from fantoma.dom import aria_diff
    parse = next(getattr(aria_diff, n) for n in dir(aria_diff)
                 if n.startswith("_parse") and callable(getattr(aria_diff, n)))
    got = parse('- button "Say \\"yes\\" now" [disabled]')
    assert 'Say "yes" now' in str(got)


# ── Link targets the snapshot writes in quotes ───────────────

@pytest.mark.parametrize("raw, want", [
    ('"#"', "#"), ('"#top"', "#top"), ('"?page=2"', "?page=2"),
    ("/a b", "/a b"), ('"/a: b"', "/a: b"), ('" /lead"', " /lead"),
    ("javascript:void(0)", "javascript:void(0)"), ("/plain", "/plain"),
    ("'it''s'", "it's"), ('/say "x"', '/say "x"'), ("", ""),
])
def test_link_target_is_stored_as_the_page_has_it(raw, want):
    from fantoma.dom.accessibility import _plain_url
    assert _plain_url(raw) == want


def test_a_script_link_can_be_clicked_after_it_is_listed():
    """href="#" and href="?page=2" links were refused as gone: the stored
    target kept the snapshot's quote marks and never equalled the live one."""
    import os
    from playwright.sync_api import sync_playwright
    from fantoma.dom.accessibility import AccessibilityExtractor
    exe = os.environ.get("FANTOMA_TEST_CHROMIUM") or "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(**({"executable_path": exe} if os.path.exists(exe) else {}))
        except Exception as e:
            pytest.skip(f"no Chromium to launch: {e}")
        try:
            page = browser.new_page()
            page.set_content(
                '<a href="#" onclick="document.title=\'reordered\';return false">Reorder</a> '
                '<a href="?page=2">Next</a> <a href="/my list">My list</a>')
            dom = AccessibilityExtractor()
            out = dom.extract(page)
            for name in ("Reorder", "Next", "My list"):
                num = int(re.search(r'\[(\d+)\] link "%s"' % name, out).group(1))
                assert dom.get_element_by_index(page, num) is not None, name
            num = int(re.search(r'\[(\d+)\] link "Reorder"', out).group(1))
            dom.get_element_by_index(page, num).click()
            assert page.title() == "reordered"
        finally:
            browser.close()


# ── Look-alikes do not crowd out the fields ──────────────────

def _thread_page(replies=125):
    els = [{"role": "link", "name": "Reply", "_context": f"user{i} wrote"} for i in range(replies)]
    els += [{"role": "textbox", "name": "Comment"}, {"role": "button", "name": "Post"},
            {"role": "link", "name": "Nested"}, {"role": "combobox", "name": "Sort by"}]
    return els


def test_look_alikes_do_not_push_the_other_controls_off_the_list():
    kept = prune_elements(_thread_page(), task="Reply to the manager with thanks", max_elements=40)
    assert len(kept) == 40
    names = {e["name"] for e in kept}
    assert {"Comment", "Post", "Nested", "Sort by"} <= names
    # The slots nothing else wants still go to the look-alikes.
    assert sum(1 for e in kept if e["name"] == "Reply") == 36


def test_one_set_of_look_alikes_takes_half_the_list_when_there_is_more_to_show():
    els = _thread_page() + [{"role": "link", "name": f"Other {i}"} for i in range(40)]
    kept = prune_elements(els, task="Reply to the manager with thanks", max_elements=40)
    assert sum(1 for e in kept if e["name"] == "Reply") == 20


def test_the_first_look_alikes_are_the_ones_kept():
    kept = prune_elements(_thread_page(), task="Reply to the manager", max_elements=40)
    shown = [e["_context"] for e in kept if e["name"] == "Reply"]
    assert shown[:3] == ["user0 wrote", "user1 wrote", "user2 wrote"]


def test_fields_below_the_cut_are_kept():
    els = [{"role": "link", "name": f"reply topic {i}"} for i in range(50)]
    els += [{"role": "textbox", "name": "Bio"}, {"role": "spinbutton", "name": "Qty"}]
    kept = prune_elements(els, task="reply topic", max_elements=20)
    assert len(kept) == 20
    assert {"Bio", "Qty"} <= {e["name"] for e in kept}


def test_a_short_page_is_not_touched():
    els = _thread_page(replies=12)
    assert len(prune_elements(els, task="Reply", max_elements=40)) == len(els)


# ── Back to a list between its items is not a loop ───────────

def _run_script(replies, max_steps=12):
    from fantoma.navigator import Navigator
    nav = Navigator()
    state = {"url": "https://site.com/list"}
    page = MagicMock()
    type(page).url = PropertyMock(side_effect=lambda: state["url"])
    page.title.return_value = "T"
    page.inner_text.side_effect = lambda *a, **k: "body of " + state["url"]
    fantoma = MagicMock()
    fantoma._engine.get_page.return_value = page
    fantoma._dom.extract.side_effect = lambda *a, **k: "[0] link 'x' " + state["url"]
    fantoma._dom.extract_content.side_effect = lambda *a, **k: "content " + state["url"]
    fantoma._dom.signature.return_value = None

    def navigate(url=None):
        state["url"] = url
        return {"success": True, "state": {"url": url}}
    fantoma.navigate.side_effect = navigate
    llm = MagicMock()
    queue = list(replies)
    llm.chat.side_effect = lambda *a, **k: queue.pop(0) if queue else "DONE"
    with patch("fantoma.navigator.aria_snapshot", return_value={}):
        with patch("fantoma.navigator.aria_diff", return_value=""):
            with patch("fantoma.navigator.classify_blocker", return_value=None):
                result = nav.execute(Subtask("check each item", "find", "done"), fantoma,
                                     llm, StateTracker(), max_steps=max_steps)
    return result, fantoma


def test_going_back_to_a_list_between_items_is_allowed():
    result, fantoma = _run_script([
        "NAVIGATE https://site.com/item/1",
        "NAVIGATE https://site.com/list",
        "NAVIGATE https://site.com/item/2",
        "NAVIGATE https://site.com/list",
        "NAVIGATE https://site.com/item/3",
        "NAVIGATE https://site.com/list",
        "DONE",
        "the answer",
    ])
    assert result.failure_reason != "navigation_loop"
    assert fantoma.navigate.call_count == 6


def test_going_back_after_a_new_note_is_allowed():
    result, fantoma = _run_script([
        "NAVIGATE https://site.com/item/1",
        "NAVIGATE https://site.com/list",
        "NAVIGATE https://site.com/item/1",
        "NOTE item 1 costs 5 pounds",
        "NAVIGATE https://site.com/list",
        "DONE",
        "the answer",
    ])
    assert result.failure_reason != "navigation_loop"


def test_bouncing_with_nothing_new_still_stops():
    result, fantoma = _run_script([
        "NAVIGATE https://site.com/item/1",
        "NAVIGATE https://site.com/list",
        "NAVIGATE https://site.com/item/1",
        "NAVIGATE https://site.com/list",
        "the answer",
    ])
    assert result.failure_reason == "navigation_loop"
    assert fantoma.navigate.call_count == 3


# ── Icon buttons named by their title ────────────────────────

def test_an_icon_button_named_by_title_can_be_clicked_in_its_row():
    """A forum's vote arrows have no text, only title="Upvote". The check
    that a number still points at the same row read both arrows as unnamed
    twins and refused every one of them as gone."""
    from playwright.sync_api import sync_playwright
    from fantoma.dom.accessibility import AccessibilityExtractor
    exe = os.environ.get("FANTOMA_TEST_CHROMIUM") or "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"
    row = ('<article><div class="row"><h1><a href="/p/{n}">{t}</a></h1>'
           '<form class="vote"><button type="button" title="Upvote" value="1" '
           'onclick="document.title=\'up {n}\'"><svg width="8" height="8"></svg></button>'
           '<span>0</span><button type="button" title="Downvote" value="-1" '
           'onclick="document.title=\'down {n}\'"><svg width="8" height="8"></svg></button>'
           '</form></div></article>')
    html = "".join(row.format(n=n, t=t) for n, t in
                   ((1, "Adults reading aloud"), (2, "Ads in audiobooks"), (3, "Book lover or not")))
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(**({"executable_path": exe} if os.path.exists(exe) else {}))
        except Exception as e:
            pytest.skip(f"no Chromium to launch: {e}")
        try:
            page = browser.new_page()
            page.set_content(html)
            dom = AccessibilityExtractor()
            out = dom.extract(page)
            m = re.search(r'\[(\d+)\] button "Upvote" \(in: Ads in audiobooks\)', out)
            assert m, out
            el = dom.get_element_by_index(page, int(m.group(1)))
            assert el is not None
            el.click()
            assert page.title() == "up 2"
            m = re.search(r'\[(\d+)\] button "Downvote" \(in: Book lover or not\)', out)
            dom.get_element_by_index(page, int(m.group(1))).click()
            assert page.title() == "down 3"
        finally:
            browser.close()


# ── Long pages are read a part at a time ─────────────────────

def _long_content(rows=400):
    return "Page content:\n" + "\n".join(f"comment {i} by user{i} score {i % 7 - 3}" for i in range(rows))


def test_the_parts_hold_every_line_once():
    from fantoma.navigator import _digest_parts
    content = _long_content()
    parts = _digest_parts(content, 1000)
    assert len(parts) > 3
    assert "\n".join(parts).split("\n") == [f"comment {i} by user{i} score {i % 7 - 3}" for i in range(400)]
    assert len(parts[0]) <= 1000 and all(len(p) <= 3000 for p in parts[1:])


def test_a_later_part_says_where_it_sits():
    content = _long_content()
    second = _page_digest(content, 1000, 1)
    assert second.startswith("(part 2 of ")
    assert "comment 0 by" not in second
    last = _page_digest(content, 1000, 99)
    assert last.endswith("(end of the page text)") and "comment 399 by" in last


def test_one_line_longer_than_a_part_is_not_lost():
    from fantoma.navigator import _digest_parts
    parts = _digest_parts("Page content:\nintro\n" + "y" * 5000 + "\nthe end", 500)
    assert "".join(parts).count("y") == 5000 and parts[-1].endswith("the end")


def test_scroll_moves_through_the_page_text():
    from fantoma.navigator import Navigator
    nav = Navigator()
    page = MagicMock()
    type(page).url = PropertyMock(return_value="https://site.com/thread")
    page.title.return_value = "T"
    fantoma = MagicMock()
    fantoma.config.extraction.agent_max_elements = 60
    fantoma.config.extraction.agent_page_text = 1000
    fantoma._engine.get_page.return_value = page
    fantoma._dom.extract.return_value = "[0] link 'x'"
    fantoma._dom.extract_content.return_value = _long_content()
    fantoma._dom.signature.return_value = None
    fantoma.scroll.return_value = {"success": True}
    seen = []
    queue = ["SCROLL down", "SCROLL down", "SCROLL up", "DONE"]

    def chat(messages, **k):
        seen.append(messages[-1]["content"])
        return queue.pop(0) if queue else "DONE"
    llm = MagicMock()
    llm.chat.side_effect = chat
    with patch("fantoma.navigator.aria_snapshot", return_value={}):
        with patch("fantoma.navigator.aria_diff", return_value=""):
            with patch("fantoma.navigator.classify_blocker", return_value=None):
                result = nav.execute(Subtask("count the comments below zero", "find", "done"),
                                     fantoma, llm, StateTracker(), max_steps=8)
    assert "this is part 1 of" in seen[0] and "comment 0 by" in seen[0]
    assert "(part 2 of " in seen[1] and "comment 0 by" not in seen[1]
    assert "(part 3 of " in seen[2]
    assert "(part 2 of " in seen[3]
    assert result.failure_reason != "scroll_limit"


# ── Sorting controls and what a click brings up stay on the list ──

def _forum_list(posts=40):
    els = []
    for i in range(posts):
        els += [{"role": "link", "name": f"Post number {i} about books"},
                {"role": "button", "name": "Upvote", "_context": f"Post number {i} about books"},
                {"role": "button", "name": "Downvote", "_context": f"Post number {i} about books"}]
    els.append({"role": "button", "name": "Sort by: Hot"})
    return els


def test_a_sort_control_is_kept_on_a_crowded_page():
    from fantoma.dom.accessibility import is_view_control
    kept = prune_elements(_forum_list(), task="Upvote the newest post in books forum", max_elements=30)
    assert len(kept) == 30
    assert "Sort by: Hot" in {e["name"] for e in kept}
    assert is_view_control({"role": "combobox", "name": "Order by price"})
    assert is_view_control({"role": "button", "name": "Filter"})
    assert not is_view_control({"role": "link", "name": "View Order"})
    assert not is_view_control({"role": "link", "name": "Order # 000000170"})
    assert not is_view_control({"role": "textbox", "name": "Sort by"})


def test_what_the_last_action_brought_up_is_kept():
    els = _forum_list()
    menu = [{"role": "link", "name": n, "_fresh": True} for n in ("New", "Active", "Top")]
    kept = prune_elements(els + menu, task="Upvote the newest post in books forum", max_elements=30)
    assert len(kept) == 30
    assert {"New", "Active", "Top", "Sort by: Hot"} <= {e["name"] for e in kept}


def test_a_reserved_control_just_above_the_cut_is_not_pushed_out():
    """Reserved controls from below the cut used to take the place of the last
    ones above it, whatever those were."""
    els = [{"role": "link", "name": f"plain {i}"} for i in range(18)]
    els += [{"role": "link", "name": "New", "_fresh": True},       # ranks 19th of 20 shown
            {"role": "link", "name": "plain 19"}]
    els += [{"role": "link", "name": f"more {i}"} for i in range(10)]
    els += [{"role": "link", "name": n, "_fresh": True} for n in ("Active", "Top")]
    kept = prune_elements(els, task="", max_elements=20)
    assert len(kept) == 20
    assert {"New", "Active", "Top"} <= {e["name"] for e in kept}


def test_a_menu_opened_by_a_click_is_listed_on_the_next_step():
    """Real page: 60 posts with vote buttons and a sort button whose choices
    only exist once it is pressed."""
    from playwright.sync_api import sync_playwright
    from fantoma.dom.accessibility import AccessibilityExtractor
    exe = os.environ.get("FANTOMA_TEST_CHROMIUM") or "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"
    posts = "".join(
        f'<article><h2><a href="/p/{i}">Post number {i} about books</a></h2>'
        f'<button title="Upvote">+</button><button title="Downvote">-</button></article>'
        for i in range(60))
    html = ('<button aria-label="Sort by: Hot" aria-haspopup="true" onclick="'
            "document.getElementById('m').hidden=false\">Hot</button>"
            '<ul id="m" hidden><li><a href="/hot">Hot</a></li><li><a href="/new">New</a></li>'
            '<li><a href="/top">Top</a></li></ul>' + posts)
    task = "Upvote the newest post in books forum"
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(**({"executable_path": exe} if os.path.exists(exe) else {}))
        except Exception as e:
            pytest.skip(f"no Chromium to launch: {e}")
        try:
            page = browser.new_page()
            page.set_content(html)
            dom = AccessibilityExtractor()
            dom.begin_step(page, turn=True)
            out = dom.extract(page, task=task, max_elements=30)
            m = re.search(r'\[(\d+)\] button "Sort by: Hot"', out)
            assert m, out
            assert 'link "New"' not in out
            dom.invalidate()
            dom.get_element_by_index(page, int(m.group(1))).click()
            dom.invalidate()
            dom.extract(page, task=task, max_elements=10)       # a read the action makes itself
            dom.begin_step(page, turn=True)
            out = dom.extract(page, task=task, max_elements=30)
            assert 'link "New"' in out and 'link "Top"' in out, out
            # A step later they are no longer news, and rank like the rest.
            dom.invalidate()
            dom.begin_step(page, turn=True)
            assert dom._seen_before[2] >= {("link", "New")}
        finally:
            browser.close()


# ── Built widgets that listen for the press, not the click ───

def test_a_widget_that_answers_the_press_or_the_release_is_clicked():
    """Select2 picks an option on mouseup and many menus open on mousedown.
    A bare el.click() sends neither, so the click was reported done and
    nothing happened."""
    from types import SimpleNamespace
    from playwright.sync_api import sync_playwright
    from fantoma.browser.actions import click_element
    exe = os.environ.get("FANTOMA_TEST_CHROMIUM") or "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"
    html = ('<script>var log=[];</script>'
            '<ul><li id="up" role="option" onmouseup="log.push(\'up\')">deeplearning</li></ul>'
            '<div id="down" role="button" onmousedown="log.push(\'down\')">Open menu</div>'
            '<div id="plain" role="button" onclick="log.push(\'click\')">Plain</div>'
            '<button id="b" onmousedown="log.push(\'bdown\')" onclick="log.push(\'bclick\')">Go</button>')
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(**({"executable_path": exe} if os.path.exists(exe) else {}))
        except Exception as e:
            pytest.skip(f"no Chromium to launch: {e}")
        try:
            page = browser.new_page()
            page.set_content(html)
            engine = SimpleNamespace(get_page=lambda: page, humanizer=None)
            for sel in ("#up", "#down", "#plain", "#b"):
                assert click_element(engine, page.query_selector(sel))
            # One of each for the built widgets; the real button is pressed
            # with the keyboard as before, so it is clicked once and no more.
            assert page.evaluate("log") == ["up", "down", "click", "bclick"]
        finally:
            browser.close()


# ── No web search of the task when it cannot help ────────────

def test_a_web_search_is_not_the_fallback_for_a_local_site_or_a_change():
    from fantoma.agent import _search_cannot_help
    from fantoma.task_spec import TaskSpec
    assert _search_cannot_help("http://localhost:9999", None, "What is the top post")
    assert _search_cannot_help("http://192.168.0.20/shop", None, "What is the price of the lamp")
    assert _search_cannot_help("https://shop.example.com", TaskSpec(raw="x", action="click"),
                               "Add the lamp to my cart")
    assert _search_cannot_help("https://forum.example.com", None, "Subscribe to the books forum")
    # Still the last resort for finding something on the public web.
    assert not _search_cannot_help("https://arxiv.org", None, "Find the newest paper on browser agents")
    assert not _search_cannot_help(None, None, "Find the newest paper on browser agents")


# ── Hover, and links inside closed menus ─────────────────────

def test_hover_is_an_action_the_model_can_ask_for():
    from fantoma.navigator import NAVIGATOR_SYSTEM, _parse_actions
    assert _parse_actions("HOVER [7]") == [("hover", {"element_id": 7})]
    assert "HOVER [number]" in NAVIGATOR_SYSTEM


def _chromium_page(html):
    from playwright.sync_api import sync_playwright
    exe = os.environ.get("FANTOMA_TEST_CHROMIUM") or "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"
    pw = sync_playwright().start()
    try:
        browser = pw.chromium.launch(**({"executable_path": exe} if os.path.exists(exe) else {}))
    except Exception as e:
        pw.stop()
        pytest.skip(f"no Chromium to launch: {e}")
    page = browser.new_page()
    page.set_content(html)

    def close():
        browser.close()
        pw.stop()
    return page, close


_MENU = """
<style>#css ul{display:none} #css:hover ul{display:block} #js ul{display:none}</style>
<nav><ul>
 <li id="js"><a id="jsa" href="/health">Health &amp; Household</a>
   <ul><li><a href="/health/oral">Oral Care</a>
     <ul><li><a href="/health/oral/children-s-dental-care.html">Children's Dental Care</a></li>
         <li><a href="https://elsewhere.example/dental-floss">Dental Floss</a></li></ul></li></ul></li>
 <li id="css"><a id="cssa" href="/home">Home &amp; Kitchen</a>
   <ul><li><a href="/home/furniture">Furniture</a></li></ul></li>
 <li><a href="/shown">Dental Floss Shown</a></li>
</ul></nav>
<script>
 // Listens on the item, not the link, and for "enter", which does not bubble.
 document.getElementById('js').addEventListener('mouseenter', function () {
   this.querySelector('ul').style.display = 'block'; });
</script>"""


def test_hover_opens_a_script_menu_and_a_css_menu():
    from types import SimpleNamespace
    from fantoma.browser.actions import hover_element
    page, close = _chromium_page(_MENU)
    try:
        engine = SimpleNamespace(get_page=lambda: page, humanizer=None)
        assert not page.is_visible("text=Oral Care")
        assert hover_element(engine, page.query_selector("#jsa"))
        assert page.is_visible("text=Oral Care")
        # Nothing answers the events here: only the real pointer opens it.
        assert not page.is_visible("text=Furniture")
        assert hover_element(engine, page.query_selector("#cssa"))
        assert page.is_visible("text=Furniture")
    finally:
        close()


def test_a_link_in_a_closed_menu_that_the_task_names_is_offered():
    from fantoma.dom.accessibility import closed_menu_links
    page, close = _chromium_page("")
    try:
        # A served page, since the links need a host to be compared with.
        page.route("https://shop.example/", lambda r: r.fulfill(
            status=200, content_type="text/html", body=_MENU))
        page.goto("https://shop.example/")
        got = closed_menu_links(
            page, 'Open the "children dental care" category page filtered to under $78')
        assert got == [("Health & Household > Oral Care > Children's Dental Care",
                        "https://shop.example/health/oral/children-s-dental-care.html")]
        # Shown links are in the normal list; other sites are not offered;
        # a name the task does not spell out is not offered.
        assert closed_menu_links(page, "Find dental floss shown in the menu") == []
        assert closed_menu_links(page, "Find the cheapest dental floss") == []
        assert closed_menu_links(page, "What is in my cart") == []
    finally:
        close()


# ── Planned steps: read from the plan, and told the whole task ──

def test_a_sentence_before_the_plan_is_not_a_step():
    from fantoma.planner import _parse_subtasks
    raw = ('Looking at the current state, the body is filled in. Here\'s the plan:\n\n'
           '1. instruction: Type "Harry Potter movie series" in the Title field | mode: interact | done_when: Title is filled\n'
           '2. instruction: Choose "movies" in the Forum dropdown | mode: interact | done_when: Forum shows movies\n')
    steps = _parse_subtasks(raw)
    assert [s.instruction for s in steps] == [
        'Type "Harry Potter movie series" in the Title field', 'Choose "movies" in the Forum dropdown']
    # A plain list with no numbers is still read line by line.
    assert len(_parse_subtasks("Open the cart\nRead the total")) == 2


def test_a_planned_step_is_shown_the_whole_task():
    from fantoma.navigator import navigator_task_block
    task = 'Post in the movies forum and ask for views with the prompt "your opinion"'
    block = navigator_task_block("Fill in the Body field", "Body is filled", task)
    assert '"your opinion"' in block and block.index("Whole task") < block.index("Subtask:")
    # The flat run's subtask is the task itself: nothing is said twice.
    assert "Whole task" not in navigator_task_block(task, "Done", task)
    assert "Whole task" not in navigator_task_block(task, "Done")


def test_the_model_is_told_not_to_swap_in_a_similar_action():
    """Asked to change the address on a shipped order, which the shop does
    not allow, the agent changed the account's default address instead."""
    from fantoma.navigator import NAVIGATOR_SYSTEM
    assert "nothing in its place" in NAVIGATOR_SYSTEM
    assert "do not carry out a similar one instead" in NAVIGATOR_SYSTEM


def test_the_control_in_the_row_the_task_names_survives_the_cut():
    """A profile page lists 30 posts, each with its own Edit link. Which post
    an Edit belongs to is only known once rows are read, and that used to
    happen after the list was cut, so the named post's Edit was dropped."""
    from fantoma.dom.accessibility import AccessibilityExtractor
    names = ["Budget report", "Garden notes", "Travel log", "Recipe box", "Reading list",
             "Car repairs", "Holiday plan", "Piano practice", "Tax return", "Shed build"]
    rows = "".join(
        f'<article><h2><a href="https://news.example/{n}">{names[n % 10]} part {n}</a></h2>'
        f'<nav><a href="/p/{n}/edit">Edit</a> <button>Delete</button></nav></article>'
        for n in range(30))
    rows = rows.replace("Shed build part 29", "The Night Agent renewed")
    page, close = _chromium_page(f"<main>{rows}</main>")
    try:
        ex = AccessibilityExtractor()
        ex.begin_step(page, turn=True)
        out = ex.extract(page, task="Edit my post on The Night Agent",
                         mode="navigate", max_elements=12, dom_order=True)
    finally:
        close()
    assert 'link "Edit" (in: The Night Agent renewed)' in out
    assert 'button "Delete" (in: The Night Agent renewed)' in out


def test_a_click_on_a_link_to_a_barred_site_is_named_as_such():
    from types import SimpleNamespace
    from fantoma.browser.domains import DomainPolicy
    from fantoma.navigator import _barred_target

    def tool(url, allowed):
        return SimpleNamespace(
            _dom=SimpleNamespace(_element=lambda n: {"role": "link", "name": "x", "_url": url}),
            _engine=SimpleNamespace(domain_policy=DomainPolicy(allowed=allowed),
                                    get_page=lambda: SimpleNamespace(url="https://forum.example/user/me")))

    held = ["forum.example"]
    assert _barred_target(tool("https://news.example/story", held), "click", {"element_id": 4}) == "news.example"
    assert _barred_target(tool("/f/books/12", held), "click", {"element_id": 4}) == ""
    # No site rules, or not a click: nothing to say.
    assert _barred_target(tool("https://news.example/story", None), "click", {"element_id": 4}) == ""
    assert _barred_target(tool("https://news.example/story", held), "type_text", {"element_id": 4}) == ""


def test_a_start_that_fails_closes_the_browser(monkeypatch):
    from fantoma import browser_tool
    from fantoma.browser_tool import Fantoma

    seen = {"stopped": 0}

    class Engine:
        def __init__(self, **kw): pass
        def start(self): pass
        def navigate(self, url): raise RuntimeError("invalid URL")
        def stop(self): seen["stopped"] += 1

    monkeypatch.setattr(browser_tool, "BrowserEngine", Engine)
    tool = Fantoma()
    with pytest.raises(RuntimeError):
        tool.start("__NOT_AN_ADDRESS__")
    assert seen["stopped"] == 1 and tool._engine is None


_TOGGLE_DROPDOWN = """
<span id="box" role="combobox" aria-expanded="false" aria-owns="opts"
      onclick="var o=this.getAttribute('aria-expanded')!=='true';
               this.setAttribute('aria-expanded',o);
               document.getElementById('opts').style.display=o?'block':'none'">Choose one</span>
<ul id="opts" role="listbox" style="display:none">
  <li role="option" onmouseup="pick(this)">art</li>
  <li role="option" onmouseup="pick(this)">books</li>
</ul>
<script>function pick(li){var b=document.getElementById('box');b.textContent=li.textContent;
  b.setAttribute('aria-expanded','false');document.getElementById('opts').style.display='none'}</script>
"""


@pytest.mark.parametrize("opened_first", [False, True])
def test_a_dropdown_the_model_already_opened_is_not_closed_by_select(opened_first):
    """CLICK then SELECT on the same built dropdown: the second click shut
    the list and SELECT found no option (WebArena forum, task 611)."""
    from types import SimpleNamespace
    from fantoma.browser_tool import Fantoma
    page, close = _chromium_page(_TOGGLE_DROPDOWN)
    try:
        tool = Fantoma.__new__(Fantoma)
        tool._engine = SimpleNamespace(get_page=lambda: page, humanizer=None)
        box = page.query_selector("#box")
        if opened_first:
            box.click()
            assert box.get_attribute("aria-expanded") == "true"
        assert tool._select_custom_dropdown(page, box, "books")
        assert page.inner_text("#box") == "books"
    finally:
        close()


@pytest.mark.parametrize("aim,value,ok", [
    ("#box", "f/books", True),            # path-style name, matched by its last part
    ("li:nth-child(2)", "books", True),   # SELECT aimed at the option itself
    ("li:nth-child(1)", "books", False),  # the wrong option is not clicked
])
def test_select_copes_with_how_models_name_a_built_option(aim, value, ok):
    from types import SimpleNamespace
    from fantoma.browser_tool import Fantoma
    page, close = _chromium_page(_TOGGLE_DROPDOWN)
    try:
        tool = Fantoma.__new__(Fantoma)
        tool._engine = SimpleNamespace(get_page=lambda: page, humanizer=None)
        if aim != "#box":
            page.click("#box")
        assert tool._select_custom_dropdown(page, page.query_selector(aim), value) is ok
        assert page.inner_text("#box") == ("books" if ok else "Choose one")
    finally:
        close()


def test_the_final_answer_is_told_what_was_already_done():
    """A "do this" task ended with "I cannot click buttons" over a post the
    run had just made: the answer step saw the page but not the actions."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch
    from fantoma import navigator as nav
    n = nav.Navigator.__new__(nav.Navigator)
    n._notes, n._history = [], ['CLICK button "Create submission" -> OK, now on /f/funny/10/x']
    page = SimpleNamespace(url="http://localhost:9999/f/funny/10/x")
    fantoma = SimpleNamespace(_engine=SimpleNamespace(get_page=lambda: page))
    llm = MagicMock(); llm.chat.return_value = "Posted."
    with patch.object(nav, "page_to_markdown", return_value={"markdown": "body", "title": "t"}):
        assert n._extract_answer(SimpleNamespace(instruction="Re-post it"), fantoma, llm) == "Posted."
    system, user = (m["content"] for m in llm.chat.call_args[0][0])
    assert "Actions already carried out" in system
    assert 'CLICK button "Create submission" -> OK' in user
    assert user.index("Actions already carried out") < user.index("Page content:")


def test_a_control_named_the_way_the_history_names_it_is_understood():
    """Gemma wrote `TYPE textbox "Comment" "..."` and `CLICK button "Post"`,
    copying "Actions so far"; both lines were thrown away."""
    from types import SimpleNamespace
    from fantoma.navigator import _parse_actions
    dom = SimpleNamespace(_last_interactive=[
        {"role": "textbox", "name": "Comment", "index": 86},
        {"role": "button", "name": "Post", "index": 91},
        {"role": "link", "name": "Edit", "index": 4},
        {"role": "link", "name": "Edit", "index": 9}])
    reply = 'TYPE textbox "Comment" "Wonderful journey"\nCLICK button "Post" -> OK\nCLICK link "Edit"'
    assert _parse_actions(reply, dom) == [
        ("type_text", {"element_id": 86, "text": "Wonderful journey"}),
        ("click", {"element_id": 91})]          # two "Edit" links: not guessed
    assert _parse_actions('CLICK [3]', dom) == [("click", {"element_id": 3})]
    assert _parse_actions('CLICK button "Post"') == []


def test_an_echoed_outcome_mark_is_not_typed_into_the_field():
    from fantoma.navigator import _parse_actions
    assert _parse_actions('TYPE [62] "It grows well." -> OK') == [
        ("type_text", {"element_id": 62, "text": "It grows well."})]
    assert _parse_actions('TYPE [5] "hello" -> OK, but nothing on the page changed') == [
        ("type_text", {"element_id": 5, "text": "hello"})]
    assert _parse_actions('SELECT [63] "books" -> FAILED') == [
        ("select", {"element_id": 63, "value": "books"})]
    # An arrow inside the quotes is the user's text.
    assert _parse_actions('TYPE [5] "a -> OK b"') == [
        ("type_text", {"element_id": 5, "text": "a -> OK b"})]


def test_a_reply_stops_at_the_action_whose_control_went_away():
    """CLICK [60] replaced the link field; TYPE [61] had nowhere to go and
    was skipped without a word, and CLICK [67] still sent the form."""
    import itertools
    from fantoma.navigator import Navigator
    nav = Navigator()
    page = MagicMock()
    type(page).url = PropertyMock(return_value="https://site.com/submit")
    page.title.return_value = "T"
    fantoma = MagicMock()
    fantoma.config.extraction.agent_max_elements = 60
    fantoma.config.extraction.agent_page_text = 1000
    fantoma._engine.get_page.return_value = page
    fantoma._dom.extract.return_value = "[60] radio 'Image'"
    fantoma._dom.extract_content.return_value = "Page content:\nform"
    fantoma._dom.signature.return_value = None
    fantoma._dom.can_resolve.side_effect = lambda page, n: n != 61
    fantoma.click.return_value = {"success": True}
    seen, queue = [], ['CLICK [60]\nTYPE [61] "http://x/y.jpg"\nCLICK [67]', "DONE"]

    def chat(messages, **k):
        seen.append(messages[-1]["content"])
        return queue.pop(0) if queue else "DONE"
    llm = MagicMock()
    llm.chat.side_effect = chat
    n = itertools.count()
    with patch("fantoma.navigator.aria_snapshot", side_effect=lambda *a, **k: {f"k{next(n)}": 1}):
        with patch("fantoma.navigator.aria_diff", return_value="- [textbox] URL"):
            with patch("fantoma.navigator.classify_blocker", return_value=None):
                nav.execute(Subtask("post the image link", "find", "done"),
                            fantoma, llm, StateTracker(), max_steps=4)
    assert fantoma.click.call_count == 1          # [67] was held back
    fantoma.type_text.assert_not_called()
    assert "TYPE [61] -> NOT DONE" in seen[1]


def test_a_reading_step_that_names_a_control_gets_the_list_and_clicks_nothing_blind():
    fantoma, _ = _rig()
    fantoma._dom.extract.side_effect = lambda page, **kw: (
        "Page content:\n  94 records found" if kw.get("mode") == "content"
        else '[0] combobox "Period"')
    _, prompts = _run(fantoma, ["CLICK [10]", "DONE", "answer"],
                      subtask=Subtask("read the top seller", "read", "done"))
    fantoma.click.assert_not_called()
    assert '[0] combobox "Period"' not in prompts[0]
    assert '[0] combobox "Period"' in prompts[1]
    assert "shown to you as text only" in prompts[1]


def test_done_in_the_same_reply_as_a_click_is_checked_against_the_page_once():
    """"CLICK sort menu; NOTE need Top; DONE" ended a forum task with the menu
    open and nothing voted (WebArena forum 717, 2026-12-09). The DONE comes
    back to the model once, with the page after the click."""
    fantoma, _ = _rig()
    result, prompts = _run(
        fantoma,
        ['CLICK [0]\nNOTE "need to switch to Top"\nDONE', "DONE", "answer"],
        subtask=Subtask("downvote the top post", "interact", "done"))
    assert fantoma.click.call_count == 1
    assert len(prompts) >= 2 and "said DONE in the same reply as an action" in prompts[1]
    assert result.status == "done"


def test_done_alone_after_a_seen_click_is_not_held_back():
    fantoma, _ = _rig()
    _, prompts = _run(
        fantoma, ["CLICK [0]", "DONE", "answer"],
        subtask=Subtask("downvote the top post", "interact", "done"))
    assert not any("same reply as an action" in p for p in prompts)


# ── unsaved edits (WebArena admin 503/539, forum 596/605, 2026-12-12) ───────

def _typing_rig():
    fantoma, state = _rig()
    fantoma._dom.extract.return_value = '[0] textbox "Nickname"'
    fantoma._dom.signature.return_value = ("textbox", "Nickname")
    fantoma.type_text.return_value = {"success": True, "state": {}}
    return fantoma, state


def test_done_after_typing_with_no_save_is_held_once():
    fantoma, _ = _typing_rig()
    result, prompts = _run(fantoma, ['TYPE [0] "Bob"', "DONE", "DONE", "answer"],
                           subtask=Subtask("change the nickname to Bob", "interact", "done"))
    assert any("site has not received a save" in p for p in prompts)
    assert result.status == "done"          # the second DONE is taken


def test_done_after_a_save_the_site_accepted_is_not_held():
    fantoma, _ = _typing_rig()
    with patch("fantoma.browser.observer.last_write", return_value=1e12):
        _, prompts = _run(fantoma, ['TYPE [0] "Bob"', "DONE", "answer"],
                          subtask=Subtask("change the nickname to Bob", "interact", "done"))
    assert not any("site has not received a save" in p for p in prompts)


def test_a_task_that_says_do_not_submit_is_not_pushed_to_save():
    fantoma, _ = _typing_rig()
    _, prompts = _run(fantoma, ['TYPE [0] "Bob"', "DONE", "answer"],
                      subtask=Subtask("fill the nickname with Bob but do not submit",
                                      "interact", "done"))
    assert not any("site has not received a save" in p for p in prompts)


# ── answers read off page 1 of a longer list (shop 124, admin 289, 2026-12-12) ─

def test_list_continues_needs_a_total_and_a_live_pager():
    from fantoma.navigator import _list_continues
    page = 'Content:\n94 records found\n[3] button "Next"\n[4] link "Page 2"'
    assert _list_continues(page) == "94 records found"
    assert _list_continues('94 records found\n[3] button "Next" [disabled]') == ""
    assert _list_continues('[3] button "Next"') == ""
    assert _list_continues('Items 1-12 of 54\n[9] link "2"') == "Items 1-12 of 54"
    assert _list_continues('Items 1-12 of 54\n[9] link "Previous"') == ""


def test_read_task_done_on_page_one_of_a_long_list_is_held_once():
    fantoma, _ = _rig()
    fantoma._dom.extract.return_value = '[0] link "Next"\n94 records found'
    result, prompts = _run(fantoma, ["DONE", "DONE", "answer"])
    assert any("may not be the whole list" in p for p in prompts)
    assert result.status == "done"
