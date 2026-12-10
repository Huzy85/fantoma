"""Tests for adaptive DOM modes — form, content, navigate."""
import pytest
from unittest.mock import MagicMock, patch


def _el(role, name, state="", raw=None):
    return {"role": role, "name": name, "state": state, "raw": raw or {}}


def _make_page(title="Test Page", url="https://example.com", snapshot=""):
    """Create a mock Playwright page with ARIA snapshot."""
    page = MagicMock()
    page.title.return_value = title
    page.url = url
    page.locator.return_value.aria_snapshot.return_value = snapshot
    # extract_aria() also asks for viewport scroll metrics. A bare MagicMock
    # returns a MagicMock, which blows up on the numeric comparison in
    # format_scroll_hints. None is the documented "no scroll info" value and
    # keeps these tests focused on extraction rather than scroll hints.
    page.evaluate.return_value = None
    return page


# ── extract_aria mode parameter ──────────────────────────────

class TestExtractAriaMode:
    """Test the mode parameter on extract_aria."""

    SNAPSHOT = (
        '- heading "Welcome" [level=1]\n'
        '- textbox "Email"\n'
        '- textbox "Password"\n'
        '- button "Sign In"\n'
        '- link "Forgot Password"\n'
        '- link "About"\n'
        '- link "Contact"\n'
    )

    def test_navigate_mode_is_default(self):
        """Navigate mode should produce the same output as before (no mode param)."""
        from fantoma.dom.accessibility import extract_aria
        page = _make_page(snapshot=self.SNAPSHOT)
        result_default = extract_aria(page, task="sign in")
        result_navigate = extract_aria(page, task="sign in", mode="navigate")
        assert result_default == result_navigate

    def test_navigate_mode_includes_numbered_elements(self):
        from fantoma.dom.accessibility import extract_aria
        page = _make_page(snapshot=self.SNAPSHOT)
        result = extract_aria(page, task="sign in", mode="navigate")
        assert "[0]" in result
        assert "Elements" in result

    def test_content_mode_delegates_to_extract_aria_content(self):
        """Content mode should call extract_aria_content, not number elements."""
        from fantoma.dom.accessibility import extract_aria
        page = _make_page(snapshot=self.SNAPSHOT)
        result = extract_aria(page, mode="content")
        # Content mode output has "Page content:" not "Elements"
        assert "Page content:" in result
        # No numbered elements
        assert "[0]" not in result

    def test_form_mode_sorts_inputs_first(self):
        """Form mode should put textbox/combobox/searchbox before other elements."""
        from fantoma.dom.accessibility import extract_aria
        snapshot = (
            '- link "Home"\n'
            '- link "About"\n'
            '- textbox "Username"\n'
            '- button "Submit"\n'
            '- textbox "Password"\n'
            '- link "Terms"\n'
            '- combobox "Country"\n'
            '- searchbox "Search"\n'
        )
        page = _make_page(snapshot=snapshot)
        result = extract_aria(page, mode="form")
        lines = [l for l in result.split("\n") if l.startswith("[") or l.startswith("*[")]
        # First elements should be inputs
        input_roles = {"textbox", "combobox", "searchbox"}
        # Check that the first 4 elements (the inputs) are input types
        first_four_roles = []
        for line in lines[:4]:
            for role in input_roles:
                if role in line:
                    first_four_roles.append(role)
                    break
        assert len(first_four_roles) == 4, f"Expected 4 input roles first, got {first_four_roles} in {lines[:4]}"

    def test_form_mode_caps_elements_at_20(self):
        """Form mode should limit to 20 elements."""
        from fantoma.dom.accessibility import extract_aria
        elements = "\n".join(f'- button "Button {i}"' for i in range(30))
        page = _make_page(snapshot=elements)
        result = extract_aria(page, mode="form")
        # Count numbered elements
        numbered = [l for l in result.split("\n") if l.startswith("[") or l.startswith("*[")]
        assert len(numbered) <= 20

    def test_form_mode_caps_headings_at_5(self):
        """Form mode should limit to 5 headings."""
        from fantoma.dom.accessibility import extract_aria
        headings = "\n".join(f'- heading "Heading {i}" [level=1]' for i in range(10))
        elements = '- textbox "Email"\n' + headings
        page = _make_page(snapshot=elements)
        result = extract_aria(page, mode="form")
        # Count heading lines in "Page text:" section
        heading_lines = [l for l in result.split("\n") if "(h1)" in l]
        assert len(heading_lines) <= 5

    def test_invalid_mode_raises(self):
        """Invalid mode should raise ValueError."""
        from fantoma.dom.accessibility import extract_aria
        page = _make_page(snapshot='- button "OK"')
        with pytest.raises(ValueError, match="mode"):
            extract_aria(page, mode="invalid")


# ── AccessibilityExtractor.extract mode pass-through ─────────

class TestAccessibilityExtractorMode:
    """Test that AccessibilityExtractor.extract passes mode correctly."""

    SNAPSHOT = (
        '- heading "Login" [level=1]\n'
        '- textbox "Email"\n'
        '- textbox "Password"\n'
        '- button "Sign In"\n'
    )

    def test_extract_passes_mode_to_extract_aria(self):
        from fantoma.dom.accessibility import AccessibilityExtractor
        ext = AccessibilityExtractor()
        page = _make_page(snapshot=self.SNAPSHOT)
        # Default mode (navigate) should include numbered elements
        result = ext.extract(page, task="sign in", mode="navigate")
        assert "[0]" in result

    def test_extract_content_mode(self):
        from fantoma.dom.accessibility import AccessibilityExtractor
        ext = AccessibilityExtractor()
        page = _make_page(snapshot=self.SNAPSHOT)
        result = ext.extract(page, task="read the page", mode="content")
        assert "Page content:" in result

    def test_extract_default_mode_is_navigate(self):
        from fantoma.dom.accessibility import AccessibilityExtractor
        ext = AccessibilityExtractor()
        page = _make_page(snapshot=self.SNAPSHOT)
        result_default = ext.extract(page, task="do something")
        result_navigate = ext.extract(page, task="do something", mode="navigate")
        assert result_default == result_navigate


# TestInferDomMode removed — _infer_dom_mode was in executor.py (deleted in v0.7 tool separation)


class TestTableColumnHints:
    """Unlabelled boxes in a grid row read as identical `textbox ""`, so the
    model could not tell the Title box from the Number box (Magento shipment
    tracking table, 2026-12-10). The column header is now the hint."""

    SNAPSHOT = (
        '- table:\n'
        '  - rowgroup:\n'
        '    - row "Carrier Title Number Action":\n'
        '      - columnheader "Carrier"\n'
        '      - columnheader "Title"\n'
        '      - columnheader "Number"\n'
        '      - columnheader "Action"\n'
        '  - rowgroup:\n'
        '    - row "Custom Value":\n'
        '      - cell "Custom Value":\n'
        '        - combobox:\n'
        '          - option "DHL"\n'
        '      - cell:\n'
        '        - textbox\n'
        '      - cell:\n'
        '        - textbox: 1Z999\n'
        '      - cell "":\n'
        '        - button "Delete"\n'
        '- textbox\n'
    )

    def test_cells_take_their_column_header(self):
        from fantoma.dom.accessibility import extract_aria
        out = extract_aria(_make_page(snapshot=self.SNAPSHOT), mode="form")
        assert 'textbox "" (in: Title)' in out
        assert 'textbox "" [value="1Z999"] (in: Number)' in out or \
            ('(in: Number)' in out and '1Z999' in out)
        # A box outside the table gets no column hint.
        lines = [l for l in out.splitlines() if 'textbox ""' in l]
        assert len(lines) == 3
        assert sum('(in:' in l for l in lines) == 2


class TestPopupMenuOfListItems:
    """A menu drawn from plain <li><span> items (Magento grid "Actions")
    was skipped as structure: it opened and nothing in it was clickable."""

    def test_list_right_after_a_button_is_a_menu(self):
        from fantoma.dom.accessibility import extract_aria
        snap = ('- button "Actions"\n'
                '- list:\n'
                '  - listitem: Delete\n'
                '  - listitem: Update attributes\n'
                '- text: 16 records found\n')
        out = extract_aria(_make_page(snapshot=snap), task="update attributes", mode="navigate")
        assert 'listitem "Update attributes"' in out
        assert 'listitem "Delete"' in out

    def test_ordinary_text_list_stays_page_text(self):
        from fantoma.dom.accessibility import extract_aria
        snap = ('- heading "Features" [level=2]\n'
                '- list:\n'
                '  - listitem: Fast delivery\n'
                '  - listitem: Free returns\n'
                '- button "Buy"\n')
        out = extract_aria(_make_page(snapshot=snap), task="buy", mode="navigate")
        assert 'listitem "Fast delivery"' not in out
        assert 'button "Buy"' in out
