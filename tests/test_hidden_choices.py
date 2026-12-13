"""Hidden radio and checkbox inputs say which option is chosen.

Found 2026-12-12 on WebArena shop admin review pages: the rating is five
hidden radios drawn as "★ ★ ★ ★ ★", so the agent read every review as 5
stars. The checked radio is now stated in words.
"""

import os

import pytest

from fantoma.dom.accessibility import AccessibilityExtractor
from fantoma.dom.hidden_choices import hidden_choices

STARS = """<title>Review</title><style>input{display:none}</style>
<div class="field"><span class="label">Rating</span>
%s
</div><button>Save Review</button>"""


def _stars(checked):
    return "".join(
        f'<input type=radio name="ratings[4]" id="Rating_{n}" value="{n}"{" checked" if n == checked else ""}>'
        f'<label for="Rating_{n}">&#9733;</label>' for n in range(5, 0, -1))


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


def test_checked_star_is_named(page):
    page.set_content(STARS % _stars(4))
    lines = hidden_choices(page)
    assert len(lines) == 1
    assert "Rating_4 selected" in lines[0] and "of 5 options" in lines[0]
    assert "identical symbols" in lines[0]


def test_no_star_checked(page):
    page.set_content(STARS % _stars(0))
    assert "nothing selected" in hidden_choices(page)[0]


def test_visible_radios_are_left_alone(page):
    page.set_content('<label><input type=radio name=a value=1 checked>One</label>'
                     '<label><input type=radio name=a value=2>Two</label>')
    assert hidden_choices(page) == []


def test_hidden_switch_reads_on_off(page):
    page.set_content('<style>input{opacity:0}</style><input type=checkbox id=s name=status checked>'
                     '<label for=s>Enable Product</label>')
    assert hidden_choices(page) == ["status: on"]


def test_snapshot_carries_the_line(page):
    page.set_content(STARS % _stars(2))
    out = AccessibilityExtractor().extract(page)
    assert "Chosen options:" in out and "Rating_2 selected" in out


def test_evaluate_failure_is_silent():
    class Broken:
        def evaluate(self, *a):
            raise RuntimeError("gone")
    assert hidden_choices(Broken()) == []
