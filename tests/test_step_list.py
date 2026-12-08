"""The page list a calling agent drives from (stage 1 of step controls).

Five things, each measured broken on saucedemo.com before this change:

* the six "Add to cart" buttons carried no product, because the product title
  there is a button and labels were only borrowed from links;
* after one of them became "Remove", the other five all got new numbers;
* a click sent the whole list back (1,333 characters) to report one change;
* one read listed 20 controls with no way to ask for more or to rank them;
* a number could resolve to the only look-alike left, which may be a
  different control from the one that was shown.

The fake page below is driven by a plain list of controls: the ARIA text, the
role locators and the row labels are all built from it, so changing the list
is changing the page. `tests/data/shop_grid.html` is the same case as real
markup, run in a real browser at the end of this file when one is installed.
"""

import os
import re

import pytest

from fantoma.browser_tool import Fantoma
from fantoma.dom import rows
from fantoma.dom.accessibility import AccessibilityExtractor
from fantoma.dom.delta import DELTA_CAP, tree_delta
from fantoma.dom.refs import GONE, SWAPPED, Ref, resolve_ref

HERE = os.path.dirname(os.path.abspath(__file__))


class El:
    def __init__(self, role, name, row=None, href=None):
        self.role, self.name, self.row, self.href = role, name, row, href

    def get_attribute(self, attr):
        return self.href if attr == "href" else None

    def evaluate(self, js, arg=None):
        """The in-page item-label check: is `arg` in this control's row."""
        return bool(self.row) and arg.lower() in self.row.lower()

    def element_handle(self):
        return self


class Loc:
    def __init__(self, els, labels=True):
        self.els, self._labels = els, labels
        self.count = lambda: len(els)
        self.first = els[0] if els else None

    def nth(self, i):
        return self.els[i]

    def evaluate_all(self, js):
        """What ROW_LABELS_JS answers: each control's row label, '' if none
        or if two rows share it."""
        if not self._labels:
            raise RuntimeError("page gone")
        got = [e.row or "" for e in self.els]
        return [g if got.count(g) == 1 else "" for g in got]


class Page:
    def __init__(self, els, url="https://shop.test/list"):
        self.els, self.url = list(els), url
        self.frames = []
        self.main_frame = object()
        self.labels = True
        self.label_reads = 0

    def locator(self, sel):
        page = self

        class Body:
            def aria_snapshot(self, **kw):
                lines = ["- main:"]
                for e in page.els:
                    lines.append(f'  - {e.role} "{e.name}"' + (":" if e.href else ""))
                    if e.href:
                        lines.append(f"    - /url: {e.href}")
                return "\n".join(lines)
        return Body()

    def title(self):
        return "Test"

    def evaluate(self, js, arg=None):
        return [True] * len(arg) if isinstance(arg, list) else None

    def get_by_role(self, role, name=None, exact=False):
        def ok(e):
            if e.role != role:
                return False
            if isinstance(name, re.Pattern):
                return bool(name.match(e.name))
            if name is None:
                return True
            return e.name == name if exact else name.lower() in e.name.lower()
        if exact:
            self.label_reads += 1
        return Loc([e for e in self.els if ok(e)], labels=self.labels)

    def query_selector_all(self, sel):
        return []

    def get_by_text(self, text, exact=False):
        return Loc([e for e in self.els if e.name == text])


PRODUCTS = ["Backpack", "Bike Light", "Bolt T-Shirt", "Fleece Jacket", "Onesie", "Red T-Shirt"]


def shop():
    """Six cards: a title button, then an identical 'Add to cart'."""
    els = []
    for p in PRODUCTS:
        els.append(El("button", f"View details for {p}", row=p))
        els.append(El("button", "Add to cart", row=p))
    return els


def numbers(ex, name="Add to cart"):
    return {e.get("_context"): e["index"] for e in ex._last_interactive if e["name"] == name}


def lines(tree):
    return [l.lstrip("*") for l in tree.splitlines() if re.match(r"\*?\[\d+\] ", l)]


# -- labels from the row -------------------------------------------------------

def test_repeated_buttons_are_labelled_with_their_item():
    page, ex = Page(shop()), AccessibilityExtractor(max_elements=40)
    tree = ex.extract(page)
    for p in PRODUCTS:
        assert f'button "Add to cart" (in: {p})' in tree
    assert tree.count('button "Add to cart"') == 6


def test_label_that_only_repeats_the_name_is_left_out():
    page, ex = Page(shop() + [El("button", "View details for Backpack", row="Backpack")]), \
        AccessibilityExtractor(max_elements=40)
    tree = ex.extract(page)
    assert "View details for Backpack\" (in:" not in tree


def test_no_labels_when_the_page_and_the_list_disagree_on_the_count():
    els = [{"role": "button", "name": "Buy", "state": ""} for _ in range(3)]

    class P:
        def get_by_role(self, *a, **k):
            return type("L", (), {"evaluate_all": lambda self, js: ["A", "B"]})()
    rows.annotate_rows(P(), els)
    assert not any(e.get("_context") for e in els)


def test_page_failure_means_no_labels_not_an_error():
    page, ex = Page(shop()), AccessibilityExtractor(max_elements=40)
    page.labels = False
    tree = ex.extract(page)
    assert tree.count('button "Add to cart"') == 6 and "(in:" not in tree


def test_row_label_replaces_the_guess_from_the_link_above():
    # The link above is a guess from list order and can belong to the item
    # before. The row is where the control sits. A control whose row gives
    # nothing keeps the guess.
    els = [{"role": "button", "name": "Add", "state": "", "_context": "Red hat"},
           {"role": "button", "name": "Add", "state": "", "_context": "Red hat"},
           {"role": "button", "name": "Add", "state": "", "_context": "Blue hat"}]

    class P:
        def get_by_role(self, *a, **k):
            return type("L", (), {"evaluate_all": lambda self, js: ["Row one", "Row two", ""]})()
    rows.annotate_rows(P(), els)
    assert [e.get("_context") for e in els] == ["Row one", "Row two", "Blue hat"]


def test_options_and_same_target_links_are_not_looked_up():
    els = ([{"role": "option", "name": "Small", "state": ""}] * 2
           + [{"role": "link", "name": "Home", "state": "", "_url": "/"},
              {"role": "link", "name": "Home", "state": "", "_url": "/"}])
    els = [dict(e) for e in els]

    class P:
        def get_by_role(self, *a, **k):
            raise AssertionError("should not be asked")
    rows.annotate_rows(P(), els)


def test_only_a_few_groups_are_looked_up_per_read():
    els = []
    for g in range(rows.MAX_GROUPS + 5):
        els += [{"role": "button", "name": f"B{g}", "state": ""} for _ in range(2)]
    asked = []

    class P:
        def get_by_role(self, role, name=None, exact=False):
            asked.append(name)
            return type("L", (), {"evaluate_all": lambda self, js: ["x", "y"]})()
    rows.annotate_rows(P(), els)
    assert len(asked) == rows.MAX_GROUPS


def test_row_labels_can_be_switched_off():
    page, ex = Page(shop()), AccessibilityExtractor(max_elements=40)
    ex.row_labels = False
    assert "(in:" not in ex.extract(page)


# -- numbers that stay put -------------------------------------------------------

def test_look_alikes_keep_their_numbers_when_one_changes():
    page, ex = Page(shop()), AccessibilityExtractor(max_elements=40)
    ex.extract(page)
    before = numbers(ex)
    page.els[3].name = "Remove"            # Bike Light was added to the cart
    ex.extract(page)
    after = numbers(ex)
    assert "Bike Light" not in after
    for p in PRODUCTS:
        if p != "Bike Light":
            assert after[p] == before[p], p
    for p in PRODUCTS:
        if p != "Bike Light":
            assert ex.get_element_by_index(page, before[p]) is page.els[PRODUCTS.index(p) * 2 + 1]


def test_the_changed_one_is_refused_under_its_old_number():
    page, ex = Page(shop()), AccessibilityExtractor(max_elements=40)
    ex.extract(page)
    bike = numbers(ex)["Bike Light"]
    page.els[3].name = "Remove"
    assert ex.get_element_by_index(page, bike) is None       # before any re-read
    ex.extract(page)
    assert ex.get_element_by_index(page, bike) is None
    assert "re-read the page" in ex.miss_message(bike)


def test_sorting_the_list_keeps_each_number_on_its_item():
    page, ex = Page(shop()), AccessibilityExtractor(max_elements=40)
    ex.extract(page)
    before = numbers(ex)
    cards = [page.els[i:i + 2] for i in range(0, 12, 2)]
    page.els = [e for card in reversed(cards) for e in card]
    ex.extract(page)
    assert numbers(ex) == before
    assert ex.get_element_by_index(page, before["Onesie"]).row == "Onesie"


def test_unlabelled_look_alikes_get_new_numbers_when_their_count_changes():
    a, b, c = (El("button", "Delete") for _ in range(3))
    page, ex = Page([a, b, c]), AccessibilityExtractor()
    ex.extract(page)
    old = [e["index"] for e in ex._last_interactive]
    page.els = [b, c]
    ex.extract(page)
    new = [e["index"] for e in ex._last_interactive]
    assert not set(old) & set(new)


def test_unlabelled_look_alikes_keep_numbers_while_their_count_holds():
    a, b = El("button", "Delete"), El("button", "Delete")
    page, ex = Page([a, b, El("button", "Save")]), AccessibilityExtractor()
    ex.extract(page)
    old = [e["index"] for e in ex._last_interactive]
    page.els[2].name = "Saved"
    ex.extract(page)
    assert [e["index"] for e in ex._last_interactive][:2] == old[:2]


# -- refuse a swapped control ----------------------------------------------------

def test_the_only_look_alike_left_is_not_taken_for_the_one_shown():
    first, second = El("button", "Delete"), El("button", "Delete")
    page, ex = Page([first, second]), AccessibilityExtractor()
    ex.extract(page)
    n_first = ex._last_interactive[0]["index"]
    page.els = [second]                    # the first row was deleted
    assert ex.get_element_by_index(page, n_first) is None
    assert ex.last_miss == (n_first, SWAPPED)
    msg = ex.miss_message(n_first)
    assert "may no longer be the control you were shown" in msg and "re-read" in msg


def test_a_lone_control_still_resolves_by_role_and_name():
    save = El("button", "Save")
    page, ex = Page([save, El("button", "Cancel")]), AccessibilityExtractor()
    ex.extract(page)
    n = ex._last_interactive[0]["index"]
    page.els = [El("button", "Help"), save]
    assert ex.get_element_by_index(page, n) is save


def test_a_vanished_look_alike_is_not_found_again_by_its_words():
    # No "Edit" button answers by role any more; a lone element with the
    # same text is something else.
    ref = Ref(4, "button", "Edit", ordinal=1, count=3)
    page = Page([El("heading", "Edit")])
    loc, status = resolve_ref(page, ref, re.compile("^$"))
    assert loc is None and status == GONE


# -- size per read ---------------------------------------------------------------

def many(n=60):
    return [El("button", f"Item {i}") for i in range(n)] + [El("textbox", "Search term")]


def test_default_read_lists_twenty():
    ex = AccessibilityExtractor()
    assert "Elements (20 of 61)" in ex.extract(Page(many()))


def test_a_read_can_ask_for_more():
    ex = AccessibilityExtractor()
    tree = ex.extract(Page(many()), max_elements=40)
    assert "Elements (40 of 61)" in tree
    assert "Elements (61 of 61)" in ex.extract(Page(many()), max_elements=500)


def test_page_order_listing():
    ex = AccessibilityExtractor()
    tree = ex.extract(Page(many()), max_elements=40, dom_order=True)
    names = re.findall(r'\] \w+ "([^"]+)"', tree)
    order = [n for n in [f"Item {i}" for i in range(60)] + ["Search term"] if n in names]
    assert names == order


def tool_on(page):
    f = Fantoma.__new__(Fantoma)
    f._task = ""
    f._last_tree = None
    f._dom = AccessibilityExtractor()
    f._engine = type("E", (), {"get_page": lambda self: page, "_context": None})()
    return f


def test_get_state_limit_hint_and_session_defaults():
    page = Page(many())
    f = tool_on(page)
    assert "Elements (20 of 61)" in f.get_state()["aria_tree"]
    assert "Elements (40 of 61)" in f.get_state(max_elements=40)["aria_tree"]
    f.list_limit, f.list_dom_order = 40, True
    tree = f.get_state()["aria_tree"]
    assert "Elements (40 of 61)" in tree
    hinted = f.get_state(max_elements=5, hint="search term")["aria_tree"]
    assert 'textbox "Search term"' in hinted and "Elements (5 of 61)" in hinted


def test_a_hinted_read_does_not_move_the_baseline_but_a_plain_snapshot_can():
    f = tool_on(Page(many()))
    f._last_tree = "old"
    f.get_state(hint="search term")
    assert f._last_tree == "old"
    tree = f.get_state(baseline=True)["aria_tree"]
    assert f._last_tree == tree


# -- change report ---------------------------------------------------------------

BEFORE = """Page: Shop
URL: https://shop.test/inventory

Elements (4 of 4):

[main]
[6] button "Add to cart" (in: Backpack)
[9] button "Add to cart" (in: Bike Light)
[3] combobox "Sort" (selected: "A to Z")
[22] button "Cart, empty"
"""
AFTER = BEFORE.replace('[9] button "Add to cart" (in: Bike Light)', '*[23] button "Remove"') \
              .replace('[22] button "Cart, empty"', '*[24] button "Cart, 1 items"')
URL = "https://shop.test/inventory"


def test_delta_reports_only_what_changed():
    d = tree_delta(BEFORE, AFTER, URL, URL)
    assert d["full"] is False and d["truncated"] is False
    assert '+ [23] button "Remove"' in d["text"]
    assert '+ [24] button "Cart, 1 items"' in d["text"]
    assert '- [9] button "Add to cart" (in: Bike Light)' in d["text"]
    assert "[6]" not in d["text"] and "*" not in d["text"]
    assert (d["added"], d["removed"], d["changed"]) == (2, 2, 0)
    assert len(d["text"]) < len(AFTER)


def test_delta_state_change_on_the_same_number():
    after = BEFORE.replace('(selected: "A to Z")', '(selected: "Z to A")')
    d = tree_delta(BEFORE, after, URL, URL)
    assert '~ [3] combobox "Sort" (selected: "Z to A")' in d["text"]
    assert d["changed"] == 1


def test_delta_no_change():
    d = tree_delta(BEFORE, BEFORE.replace("[6]", "*[6]"), URL, URL)
    assert d["text"] == "No change on the page." and d["full"] is False


def test_delta_new_page_sends_the_whole_list_without_marks():
    d = tree_delta(BEFORE, AFTER, URL, "https://shop.test/cart")
    assert d["full"] is True and d["text"].startswith("New page.")
    assert '[23] button "Remove"' in d["text"] and "*[" not in d["text"]
    assert tree_delta(None, AFTER, URL, URL)["full"] is True


def test_delta_query_change_on_the_same_page_is_a_delta_with_the_url():
    d = tree_delta(BEFORE, AFTER, URL, URL + "?sort=za")
    assert d["full"] is False and f"URL: {URL}?sort=za" in d["text"]


def test_delta_title_and_page_text():
    before = BEFORE + "\nPage text:\nYour cart is empty\n"
    after = (BEFORE + "\nPage text:\nOne item in your cart\n").replace("Page: Shop", "Page: Shop (1)")
    d = tree_delta(before, after, URL, URL)
    assert "Title: Shop (1)" in d["text"]
    assert "+ text: One item in your cart" in d["text"]
    assert "- text: Your cart is empty" in d["text"]


def big(n, tag="a"):
    rows_ = "\n".join(f'[{i}] link "{tag} story number {i} with a long headline"' for i in range(n))
    return f"Page: News\nURL: https://news.test/\n\nElements ({n} of {n}):\n\n[main]\n{rows_}\n"


def test_delta_over_the_cap_is_cut_and_says_so():
    before = big(400)
    after = before
    for i in range(0, 400, 4):             # a quarter of the lines change state
        after = after.replace(f'[{i}] link "a story number {i} with a long headline"',
                              f'[{i}] link "a story number {i} with a long headline" [visited]')
    d = tree_delta(before, after, "https://news.test/", "https://news.test/")
    assert d["truncated"] is True and d["full"] is False
    assert len(d["text"]) <= DELTA_CAP
    assert "more changes not shown" in d["text"] and "snapshot" in d["text"]


def test_delta_longer_than_the_list_sends_the_list():
    before, after = big(10, "a"), big(10, "b").replace("[", "[1")
    d = tree_delta(before, after, "https://news.test/", "https://news.test/")
    assert d["full"] is True and "Most of the page changed." in d["text"]


def test_new_page_over_the_cap_is_cut_and_says_so():
    d = tree_delta(None, big(400))
    assert d["full"] and d["truncated"] and len(d["text"]) <= DELTA_CAP
    assert "snapshot" in d["text"]


def test_action_result_carries_the_delta_and_still_the_full_state():
    f = Fantoma.__new__(Fantoma)
    f._task = ""
    f._last_tree = BEFORE
    f.get_state = lambda **kw: {"url": URL, "title": "Shop", "aria_tree": AFTER,
                                "errors": [], "tab_count": 1}
    r = f._action_result(True, pre_url=URL)
    assert r["state"]["aria_tree"] == AFTER
    assert '+ [23] button "Remove"' in r["delta"]["text"]
    assert r["changed"] is True
    again = f._action_result(True, pre_url=URL)
    assert again["delta"]["text"] == "No change on the page."


# -- the same case as real markup, in a real browser ------------------------------

@pytest.fixture(scope="module")
def grid():
    cf = pytest.importorskip("camoufox.sync_api")
    try:
        cm = cf.Camoufox(headless=True)
        browser = cm.__enter__()
    except Exception as e:
        pytest.skip(f"no Camoufox: {e}")
    try:
        page = browser.new_page()
        page.set_content(open(os.path.join(HERE, "data", "shop_grid.html")).read())
        yield page
    finally:
        cm.__exit__(None, None, None)


def test_real_page_labels_numbers_and_refusal(grid):
    page = grid
    ex = AccessibilityExtractor(max_elements=80)
    tree = ex.extract(page, dom_order=True)
    for name in ("Canvas Backpack", "Bike Light", "Bolt T-Shirt", "Fleece Jacket",
                 "Baby Onesie", "Red T-Shirt (Test)"):
        assert f'button "Add to cart" (in: {name})' in tree, tree
    # table rows: each Edit and Delete carries the person, never "In post"
    for person in ("Ana Pop", "Ben Okoro", "Cai Lin"):
        assert f'button "Edit" (in: {person})' in tree, tree
        assert f'button "Delete" (in: {person})' in tree, tree
    assert "(in: In post)" not in tree
    # two unrelated "Search" buttons are not rows of anything
    assert tree.count('button "Search"') == 2
    assert 'button "Search" (in:' not in tree
    # a title that only repeats the name adds nothing
    assert 'View details for Bike Light" (in:' not in tree

    before = numbers(ex)
    bike = before["Bike Light"]
    ex.get_element_by_index(page, bike).click()
    after_tree = ex.extract(page, dom_order=True)
    after = numbers(ex)
    assert "Bike Light" not in after
    assert {k: v for k, v in before.items() if k != "Bike Light"} == after
    assert ex.get_element_by_index(page, bike) is None
    d = tree_delta(tree, after_tree, page.url, page.url)
    assert d["full"] is False and len(d["text"]) < 300, d["text"]
    assert 'button "Remove"' in d["text"] and "Cart, 1 items" in d["text"]

    # deleting a table row: the other rows keep their numbers
    people = numbers(ex, "Delete")
    ex.get_element_by_index(page, people["Ana Pop"]).click()
    ex.extract(page, dom_order=True)
    left = numbers(ex, "Delete")
    assert left == {k: v for k, v in people.items() if k != "Ana Pop"}

    # two "Dismiss" buttons with nothing to tell them apart: once one goes,
    # the old number of either is refused instead of landing on the survivor
    dismiss = [e["index"] for e in ex._last_interactive if e["name"] == "Dismiss"]
    assert len(dismiss) == 2
    ex.get_element_by_index(page, dismiss[0]).click()
    assert ex.get_element_by_index(page, dismiss[1]) is None
    assert ex.last_miss == (dismiss[1], SWAPPED)


def test_row_labels_are_read_only_for_groups_on_the_list():
    from fantoma.dom import rows

    asked = []

    class P:
        def get_by_role(self, role, name=None, exact=False):
            asked.append((role, name))
            raise RuntimeError("no page")

    els = [{"role": "button", "name": "Add"}, {"role": "button", "name": "Add"},
           {"role": "link", "name": "More", "_url": "/a"}, {"role": "link", "name": "More", "_url": "/b"}]
    rows.annotate_rows(P(), els, only={("button", "Add")})
    assert asked == [("button", "Add")]


# Names with a colon: the snapshot quotes the whole line, readers must still see it

def test_quoted_snapshot_lines_are_unwrapped():
    from fantoma.dom.page_reads import plain_keys

    raw = "\n".join([
        "- 'link \"Sapiens: A Brief History of Humankind\"':",
        "  - 'img \"Sapiens: A Brief History of Humankind\"'",
        "- 'heading \"It''s here: now\" [level=3]':",
        "- link \"Sharp Objects\":",
        "- text: 'quoted words: kept as they are'",
        "- button \"Don't\"",
    ])
    assert plain_keys(raw).split("\n") == [
        '- link "Sapiens: A Brief History of Humankind":',
        '  - img "Sapiens: A Brief History of Humankind"',
        '- heading "It\'s here: now" [level=3]:',
        '- link "Sharp Objects":',
        "- text: 'quoted words: kept as they are'",
        '- button "Don\'t"',
    ]


def test_control_with_a_colon_in_its_name_is_listed():
    from fantoma.dom.accessibility import extract_aria

    class Body:
        def aria_snapshot(self, timeout=None):
            return ("- 'link \"Sapiens: A Brief History\"':\n"
                    "  - /url: /sapiens\n"
                    "- button \"Add to basket\"")

    class P:
        url = "https://shop.test/"
        frames = []
        main_frame = None
        def title(self): return "Shop"
        def locator(self, sel): return Body()
        def evaluate(self, *a, **k): return None

    out = extract_aria(P(), row_labels=False)
    assert 'link "Sapiens: A Brief History"' in out


# ── New sentences in the change report ───────────────────────

_ARIA_BEFORE = '''- banner:
  - link "Home":
    - /url: /
- main:
  - heading "Key Presses" [level=3]
  - paragraph: Key presses are often used to interact with a website.
  - textbox
  - paragraph
- contentinfo:
  - text: Powered by
  - link "Elemental Selenium":
    - /url: http://elementalselenium.com/
'''
_ARIA_AFTER = _ARIA_BEFORE.replace("  - paragraph\n", '  - paragraph: "You entered: A"\n')


def test_page_words_reads_paragraphs_messages_and_cells_not_controls():
    from fantoma.dom.delta import page_words
    aria = _ARIA_AFTER + '''- alert: Your username is invalid!
- status "Saved"
- table:
  - row "Jason 50.00":
    - cell "Jason"
    - cell "50.00"
- button "Add to cart"
- listitem: 'It''s here'
'''
    words = page_words(aria)
    assert "You entered: A" in words
    assert "Key presses are often used to interact with a website." in words
    assert "Your username is invalid!" in words
    assert "Saved" in words and "Jason" in words and "50.00" in words
    assert "Powered by" in words
    # Controls, headings, landmarks and link addresses are not page text.
    for not_text in ("Add to cart", "Key Presses", "Home", "/", "Elemental Selenium"):
        assert not_text not in words
    assert len(words) == len(set(words))


def test_page_words_is_bounded_and_survives_junk():
    from fantoma.dom.delta import page_words
    assert page_words("") == [] and page_words(None) == []
    many = "\n".join(f"- paragraph: line {i}" for i in range(5000))
    assert len(page_words(many)) == 800
    assert page_words("not a snapshot\n\x00\n- paragraph:") == []


def test_delta_reports_a_new_sentence_when_the_list_did_not_change():
    from fantoma.dom.delta import page_words, tree_delta
    tree = ('Page: The Internet\nURL: https://x.test/key_presses\n\nElements (1 of 1):\n\n'
            '[0] textbox ""\n\nPage text:\n  (h3) Key Presses\n\n[End of page]')
    without = tree_delta(tree, tree)
    assert without["text"] == "No change on the page."
    d = tree_delta(tree, tree, words_before=page_words(_ARIA_BEFORE), words_after=page_words(_ARIA_AFTER))
    assert d["full"] is False
    assert d["text"].splitlines() == ["Changed (+ new, ~ changed, - gone):", "+ text: You entered: A"]


def test_delta_does_not_repeat_text_the_list_already_reports():
    from fantoma.dom.delta import tree_delta
    before = 'Page: P\n\nElements (1 of 1):\n\n[0] button "Go"\n\nPage text:\n  (h1) Shop\n' + "  filler\n" * 30
    after = before + "  Saved\n  (h2) Done\n"
    d = tree_delta(before, after, words_before=["filler"], words_after=["filler", "Saved", "Done"])
    assert d["text"].count("Saved") == 1 and d["text"].count("Done") == 1


def test_delta_caps_new_sentences_and_cuts_long_ones():
    from fantoma.dom.delta import tree_delta
    tree = 'Page: P\n\nElements (1 of 1):\n\n[0] button "Go"\n' + "\n".join(f"[{i}] link \"l{i}\"" for i in range(1, 80))
    fresh = [f"sentence {i}" for i in range(20)] + ["x" * 900]
    d = tree_delta(tree, tree, words_before=[], words_after=["x" * 900] + fresh[:20])
    lines = d["text"].splitlines()
    assert len([l for l in lines if l.startswith("+ text: ")]) == 7
    assert lines[1] == "+ text: " + "x" * 200 + "..."
    assert lines[-1] == "+ text: ... and 15 more new lines of text."
    assert len(d["text"]) < 2000


def test_delta_without_words_is_what_it_was():
    from fantoma.dom.delta import tree_delta
    a = 'Page: P\n\nElements (2 of 2):\n\n[0] button "Add to cart"\n[1] link "Cart"\n' + "[9] link \"x\"\n" * 20
    b = a.replace('button "Add to cart"', 'button "Remove"')
    assert tree_delta(a, b) == tree_delta(a, b, words_before=None, words_after=["anything"])


def test_a_quoted_line_with_its_own_text_is_read():
    """`- 'button "Sort by: Hot"': Hot` (a label with a colon, plus text of
    its own) was left quoted, so the button was missing from the list."""
    from fantoma.dom.page_reads import plain_keys
    from fantoma.dom.accessibility import _parse_aria_line
    raw = "- 'button \"Sort by: Hot\"': Hot\n- 'textbox \"Note: optional\"': it''s here\n- text: 'a: b'"
    lines = plain_keys(raw).split("\n")
    assert lines[0] == '- button "Sort by: Hot": Hot'
    assert _parse_aria_line(lines[0]) == {"role": "button", "name": "Sort by: Hot"}
    assert _parse_aria_line(lines[1])["name"] == "Note: optional"
    assert lines[2] == "- text: 'a: b'"
