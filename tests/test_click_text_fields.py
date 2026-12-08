"""Clicking a field you type in must not send its form.

click_element activates things with the keyboard: focus, then Enter. In a
text box Enter is "submit", so `fantoma click` on the search box of a
one-field form sent the form empty. Found 2026-12-07 reading agent
transcripts; the unit suite had nothing on it.
"""

import os

import pytest

from fantoma.browser.actions import click_element

FORM = """<form onsubmit="event.preventDefault(); document.title = 'submitted'">
  %s
</form>
<div id="rich" contenteditable="true">hello</div>
<script>
  document.title = 'idle';
  window.clicks = 0;
  document.addEventListener('click', e => { if (e.target.id) window.clicks++; });
</script>"""

FIELDS = {
    "text": '<input id="f" name="q">',
    "search": '<input id="f" type="search" name="q">',
    "email": '<input id="f" type="email" name="q">',
    "password": '<input id="f" type="password" name="q">',
    "number": '<input id="f" type="number" name="q">',
    "date": '<input id="f" type="date" name="q">',
    "combobox": '<input id="f" role="combobox" name="q">',
    "textarea": '<textarea id="f" name="q"></textarea><input type="submit" value="Go">',
}


@pytest.fixture(scope="module")
def page():
    sync_api = pytest.importorskip("playwright.sync_api")
    exe = os.environ.get("FANTOMA_TEST_CHROMIUM") or "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"
    try:
        pw = sync_api.sync_playwright().start()
    except Exception as e:
        pytest.skip(f"playwright unavailable: {e}")
    try:
        browser = pw.chromium.launch(**({"executable_path": exe} if os.path.exists(exe) else {}))
    except Exception as e:
        pw.stop()
        pytest.skip(f"no Chromium available: {e}")
    yield browser.new_page()
    browser.close()
    pw.stop()


class _Engine:
    humanizer = None

    def __init__(self, page):
        self._page = page

    def get_page(self):
        return self._page


@pytest.mark.parametrize("kind", sorted(FIELDS))
def test_clicking_a_value_field_focuses_it_and_sends_nothing(page, kind):
    page.set_content(FORM % FIELDS[kind])
    assert click_element(_Engine(page), "#f") is True
    page.wait_for_timeout(50)
    assert page.title() == "idle"                                    # the form was not sent
    assert page.evaluate("document.activeElement.id") == "f"         # the cursor is in the field
    assert page.evaluate("window.clicks") == 1                       # and the page saw a click
    if kind not in ("date", "number"):
        page.keyboard.type("abc")
        assert page.evaluate("document.getElementById('f').value") == "abc"


def test_clicking_editable_text_adds_no_line(page):
    page.set_content(FORM % FIELDS["text"])
    assert click_element(_Engine(page), "#rich") is True
    assert page.inner_text("#rich") == "hello"
    assert page.evaluate("document.activeElement.id") == "rich"
    assert page.title() == "idle"


@pytest.mark.parametrize("button", ['<input id="f" type="submit" value="Go">', '<button id="f">Go</button>',
                                    '<input name="q"><input id="f" type="image" alt="Go">'])
def test_a_button_is_still_pressed(page, button):
    page.set_content(FORM % button)
    assert click_element(_Engine(page), "#f") is True
    page.wait_for_timeout(50)
    assert page.title() == "submitted"


def test_a_checkbox_is_still_ticked(page):
    page.set_content(FORM % '<input id="f" type="checkbox">')
    assert click_element(_Engine(page), "#f") is True
    assert page.evaluate("document.getElementById('f').checked") is True
    assert page.title() == "idle"
