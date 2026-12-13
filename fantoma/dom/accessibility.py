"""Accessibility-based DOM extraction — presents Fantoma as assistive technology.

Uses Playwright's ARIA snapshot instead of raw DOM traversal.
This gives cleaner, more structured data AND sites are legally
required to support it (WCAG 2.1, ADA, Equality Act 2010).

Screen readers interact with pages this way — Fantoma does the same.
"""

import json
import logging
import re
from typing import Optional, Any

log = logging.getLogger("fantoma.accessibility")

from fantoma.dom.page_reads import QNAME, PageSnapshot, plain_name, read_aria, safe_evaluate
from fantoma.dom.rows import annotate_rows
from fantoma.dom.refs import (AMBIGUOUS, GONE, SWAPPED, RefRegistry,
                              ambiguous_message, gone_message, page_key,
                              resolve_ref, swapped_message)


def page_title(page) -> str:
    """The page's title, read safely across a navigation.

    A key press or a form submit starts a navigation; if the new document
    commits while the title is read, Playwright raises "Execution context
    was destroyed". Seen on the fast path's search step: Enter submitted
    the form and the state extraction straight after it raised, so a
    search that had worked was reported as not done. Wait for the new
    document and read again; fall back to the URL.
    """
    from fantoma.dom.page_reads import bounded
    for attempt in range(2):
        try:
            return bounded(page.title, label="page title")
        except Exception as e:
            if attempt:
                log.debug("Page title unavailable: %s", e)
                break
            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
    try:
        return page.url
    except Exception:
        return ""

# ARIA roles that represent interactive elements
INTERACTIVE_ROLES = {
    "button", "link", "textbox", "combobox", "searchbox",
    "checkbox", "radio", "slider", "switch", "tab",
    "menuitem", "option", "spinbutton",
    # These were in neither this set nor SKIP_ROLES, so they were silently
    # dropped and could never be acted on: file trees, checkable menu items
    # and radio-style menu items all rendered as if they did not exist.
    "treeitem", "menuitemcheckbox", "menuitemradio",
}

# Form controls worth listing even with no accessible name.
#
# A bare `- checkbox` in the snapshot is a real, clickable control, and an
# unlabelled one is common: it is a WCAG 4.1.2 failure on the site's part,
# not a reason for us to pretend it is not there. Requiring a name dropped
# BOTH checkboxes on the-internet.herokuapp.com/checkboxes, so the only
# elements offered for "tick the first checkbox" were the GitHub ribbon and
# a footer link — the task was unwinnable no matter which model was driving.
#
# Deliberately excludes link/button/menuitem/option/tab: an unnamed one of
# those is usually an icon or decoration, and admitting them floods the list
# on real sites without adding anything actionable.
UNNAMED_OK_ROLES = {
    "checkbox", "radio", "textbox", "combobox", "searchbox",
    "switch", "spinbutton", "slider",
}

# Roles to skip (structural, not interactive)
SKIP_ROLES = {
    "separator", "presentation", "none", "generic",
    "paragraph", "group", "list", "listitem",
    "navigation", "main", "banner", "contentinfo",
    "complementary", "region", "article", "section",
    "img",  # Images without interaction
}

# ARIA landmark roles — tracked for parent-context grouping
LANDMARK_ROLES = {
    "form", "navigation", "region", "main", "banner",
    "contentinfo", "complementary", "search",
}

# Defaults — overridden by ExtractionConfig when available
MAX_ELEMENTS = 20
MAX_HEADINGS = 25
MAX_CONTENT_ELEMENTS = 120

# Matches only an empty accessible name (see get_element_by_index).
_EMPTY_NAME = re.compile(r"^$")

# `- role: words` lines in the snapshot — the unquoted text form.
_TEXT_LINE = re.compile(
    r'^\s*-\s+(text|paragraph|listitem|strong|emphasis|code|blockquote|caption|'
    r'term|definition|contentinfo|note|status|alert|time|mark|superscript|'
    r'subscript|deletion|insertion):\s+(.+?)\s*$'
)

# Navigation/UI noise — names that indicate chrome, not content
NAV_NOISE = {
    "close", "dismiss", "menu", "toggle", "collapse", "expand",
    "show", "hide", "previous", "next", "back", "forward",
    "notifications", "settings", "preferences", "manage",
    "create a new", "add folder", "add label",
    # Page furniture that sits at the top of the DOM on a lot of sites and so
    # wins every tie. A "Fork me on GitHub" ribbon held slot [0] on a page
    # whose only task was ticking a checkbox; a cheap model clicked it and left.
    "fork me", "skip to", "skip navigation", "back to top",
    "cookie", "privacy policy", "terms of service", "terms of use",
}


# Landmarks that hold site furniture rather than page content.
_CHROME_LANDMARKS = {"navigation", "banner", "contentinfo"}


def _host(url: str) -> str:
    """Hostname of an absolute URL, without a leading www. Empty if relative."""
    if not url or "://" not in url:
        return ""
    host = url.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0].lower()
    return host[4:] if host.startswith("www.") else host


def _is_nav_noise(name: str) -> bool:
    """Check if an element name is navigation/UI noise rather than content."""
    name_lower = name.lower()
    return any(noise in name_lower for noise in NAV_NOISE)


# Submit/action button patterns (boosted in pruning)
SUBMIT_PATTERNS = {
    "next", "continue", "sign in", "submit", "login",
    "search", "sign up", "register", "create", "confirm",
    "log in", "proceed", "send", "verify", "done",
}

# Stop words removed from task for keyword extraction
_STOP_WORDS = {
    "the", "a", "an", "to", "in", "on", "at", "for", "of", "and",
    "or", "is", "are", "was", "were", "be", "been", "being", "have",
    "has", "had", "do", "does", "did", "will", "would", "could",
    "should", "may", "might", "shall", "can", "this", "that", "these",
    "those", "it", "its", "i", "my", "me", "we", "our", "you", "your",
    "go", "get", "use", "find", "with", "from", "into", "then",
}


def get_scroll_info(page) -> dict | None:
    """Get viewport scroll position metrics via JavaScript.

    Returns dict with pixels_above, pixels_below, pages_above, pages_below.
    Returns None on any error (JS eval failure, headless quirks, etc.).
    """
    try:
        return safe_evaluate(page, """() => {
            const vh = window.innerHeight;
            const ph = Math.max(document.documentElement.scrollHeight, document.body.scrollHeight || 0);
            const sy = window.scrollY || window.pageYOffset || 0;
            const below = Math.max(0, ph - (vh + sy));
            return {
                pixels_above: Math.round(sy),
                pixels_below: Math.round(below),
                pages_above: vh > 0 ? +(sy / vh).toFixed(1) : 0,
                pages_below: vh > 0 ? +(below / vh).toFixed(1) : 0,
            }
        }""")
    except Exception:
        return None


def format_scroll_hints(info: dict | None) -> tuple[str, str]:
    """Format scroll info into header/footer hint lines.

    Returns (above_hint, below_hint). Both empty strings if info is None.
    """
    if info is None:
        return "", ""

    THRESHOLD = 4

    if info["pixels_above"] <= THRESHOLD:
        above = "[Top of page]"
    else:
        above = (f"... {info['pixels_above']} pixels above ({info['pages_above']} pages), "
                 f"already in this list ...")

    if info["pixels_below"] <= THRESHOLD:
        below = "[End of page]"
    else:
        # The list is read from the whole page, not the visible part, so
        # "scroll down for more" sent models scrolling a page that had
        # nothing more to give until the stale-scroll stop ended the run.
        below = (f"... {info['pixels_below']} pixels below ({info['pages_below']} pages), "
                 f"already in this list ...")

    return above, below


# Controls that move through a list that continues on another page. A list
# cut to the top N by relevance dropped these first ("next" and "previous"
# count as navigation noise), so a model reading page 1 of 4 was never shown
# that pages 2 to 4 existed (measured 2026-12-08 on a shop's order history:
# 7 of 10 rows listed, no pager, the model stopped and reported a part count).
_PAGING_NAME = re.compile(
    r"^(?:page\s+)?(?:next|previous|prev|older|newer|first|last|more|"
    r"load more|show more|see more|view more|more results|\d{1,4}|[«»‹›]+)"
    r"(?:\s+page)?(?:\s*[«»‹›→←]+)?$", re.IGNORECASE)
_PAGING_RESERVE = 6   # most paging controls kept when the list overflows
# Fields a person types or picks a value in. A page has few of them and a
# task that enters anything needs them, so up to this many are always listed.
_FIELD_ROLES = {"textbox", "searchbox", "combobox", "spinbutton"}
_FIELD_RESERVE = 8
# Controls that change which rows a list shows or their order ("Sort by: Hot",
# "Filter", "Order by price"). A page has one or two and they name no word of
# the task, so on a forum page with 154 controls the sort button was cut and
# "the newest post" could not be reached (measured 2026-12-08).
_VIEW_NAME = re.compile(
    r"^(?:sort|sorted|sorting|filter|filters)\b|\b(?:sort|order|filter|group)(?:ed)? by\b",
    re.IGNORECASE)
_VIEW_ROLES = {"button", "link", "combobox", "listbox", "menuitem", "tab"}
_VIEW_RESERVE = 3
# Controls that were not on the page at the read before the last action: the
# menu a button opened, the dialog a link raised. They are the page's answer
# to that action, so they are always listed. More than this many new at once
# is a redrawn page, not an answer, and is ranked as usual.
_FRESH_MAX = 12


_CLOSED_MENU_JS = """() => {
  const seen = new Set(), out = [];
  const shown = el => el.checkVisibility
      ? el.checkVisibility({opacityProperty: true, visibilityProperty: true})
      : el.getClientRects().length > 0;
  const label = el => (el.textContent || '').replace(/\\s+/g, ' ').trim();
  const links = document.querySelectorAll(
      'nav a[href], [role=navigation] a[href], [role=menubar] a[href], [role=menu] a[href]');
  for (const a of links) {
    if (out.length >= 3000) break;
    if (shown(a)) continue;
    const name = label(a);
    if (!name || name.length > 80) continue;
    const href = a.href;
    if (!/^https?:/.test(href) || a.host !== location.host || seen.has(href)) continue;
    seen.add(href);
    const path = [];
    for (let li = a.closest('li'); li; li = li.parentElement && li.parentElement.closest('li')) {
      const head = li.querySelector(':scope > a, :scope > button, :scope > span');
      const t = head ? label(head) : '';
      if (t) path.unshift(t.slice(0, 60));
    }
    out.push({name, href, path: path.join(' > ') || name});
  }
  return out;
}"""
_CLOSED_MENU_MOST = 5


def _phrase(text: str) -> str:
    """Words only, lower case, plural and possessive endings dropped, so that
    "Children's Dental Care" and "children dental care" compare equal."""
    text = re.sub(r"['\u2019]s\b", "", text.lower().replace("&", " and "))
    words = re.sub(r"[^a-z0-9]+", " ", text).split()
    return " ".join(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
                    for w in words)


def closed_menu_links(page, task: str, most: int = _CLOSED_MENU_MOST) -> list[tuple[str, str]]:
    """Links inside closed menus whose name the task spells out.

    A shop's category menu holds hundreds of links that exist in the page
    and are not shown until the mouse rests on their parent, so they are in
    no list the model sees. Asked for "the children dental care category",
    it guessed addresses for forty steps. The link is on the page: when the
    task names it word for word, say where it leads. Returns (path, address)
    pairs, longest name first.
    """
    wanted = f" {_phrase(task)} "
    if len(wanted) < 6:
        return []
    try:
        found = page.evaluate(_CLOSED_MENU_JS) or []
    except Exception:
        return []
    hits = []
    for item in found:
        name = _phrase(item.get("name", ""))
        if (" " in name or len(name) >= 5) and f" {name} " in wanted:
            hits.append((len(name), item.get("path") or item["name"], item["href"]))
    hits.sort(key=lambda h: -h[0])
    return [(path, href) for _, path, href in hits[:most]]


def is_view_control(el: dict) -> bool:
    """True for a control that sorts or filters a list."""
    if el.get("role") not in _VIEW_ROLES:
        return False
    return bool(_VIEW_NAME.search((el.get("name") or "").strip()))


def is_paging_control(el: dict) -> bool:
    """True for a link or button that pages through a list (Next, Page 2)."""
    if el.get("role") not in ("link", "button"):
        return False
    return bool(_PAGING_NAME.match((el.get("name") or "").strip()))


def prune_elements(elements: list[dict], task: str = "", max_elements: int = 20,
                   page_url: str = "") -> list[dict]:
    """Score and rank elements by relevance to the task. Returns top N.

    Scoring:
      +3  element name contains a task keyword (substring match, cumulative)
      +2  element landmark contains a task keyword
      +2  textbox/combobox/searchbox (form inputs)
      +2  name matches a submit pattern
      +1  checkbox or radio
      -2  name matches navigation noise
      -2  link to another site whose name matches no task keyword
      -1  sits in the site header, footer or nav and matches no keyword
       0  baseline

    Ties keep DOM order, so without the last two signals page furniture at
    the top of the document (a repository ribbon, a logo link) outranked the
    one control the task was about.
    """
    page_host = _host(page_url)
    task_lower = task.lower()
    words = task_lower.split()
    keywords = [w for w in words if w not in _STOP_WORDS and len(w) > 1]

    scored = []
    for el in elements:
        score = 0
        name_lower = el.get("name", "").lower()
        role = el.get("role", "")

        # Substring keyword matching, cumulative across all keywords.
        # The inferred context counts too: the button for a named product is
        # called "Add to cart" and matches no keyword at all, so scoring the
        # name alone leaves the one control the task is about ranked bottom.
        context_lower = (el.get("_context") or "").lower()
        for kw in keywords:
            if kw in name_lower:
                score += 3
            if context_lower and kw in context_lower:
                score += 3

        # Landmark keyword matching
        landmark = (el.get("_landmark") or "").lower()
        if landmark and keywords:
            for kw in keywords:
                if kw in landmark:
                    score += 2
                    break

        if role in ("textbox", "combobox", "searchbox"):
            score += 2

        if any(p in name_lower for p in SUBMIT_PATTERNS):
            score += 2

        if role in ("checkbox", "radio"):
            score += 1

        paging = is_paging_control(el)
        if _is_nav_noise(name_lower) and not paging:
            score -= 2

        matched = any(kw in name_lower or (context_lower and kw in context_lower)
                      for kw in keywords)
        if not matched:
            href_host = _host(el.get("_url", ""))
            if role == "link" and page_host and href_host and href_host != page_host:
                score -= 2
            if landmark.split(":")[0] in _CHROME_LANDMARKS:
                score -= 1

        scored.append((score, el))

    scored.sort(key=lambda x: x[0], reverse=True)
    if len(scored) > max_elements:
        # One set of look-alikes may fill half the list and no more. A thread
        # with 125 comments has 125 "Reply" links, and a task with the word
        # "reply" in it ranked every one of them above the comment box and
        # the Post button, which then fell off the list.
        share = max(10, max_elements // 2)
        taken: dict[tuple, int] = {}
        front, back = [], []
        for item in scored:
            key = (item[1].get("role", ""), item[1].get("name", ""))
            taken[key] = taken.get(key, 0) + 1
            (front if taken[key] <= share else back).append(item)
        scored = front + back
    kept = scored[:max_elements]
    if len(scored) > max_elements:
        # Controls kept whatever their rank, a few of each kind, taken in rank
        # order from the whole page: paging (without it the rest of a list
        # cannot be reached), fields (without them nothing can be entered),
        # what the last action brought up, and sorting. They used to be picked
        # only from below the cut and put in place of the last ones above it,
        # which threw out a reserved control that had ranked just above the
        # line (the "New" choice of a sort menu, 2026-12-08).
        must: dict[int, tuple] = {}

        def reserve(pred, most):
            for x in [x for x in scored if pred(x[1])][:most]:
                must.setdefault(id(x[1]), x)

        reserve(is_paging_control, _PAGING_RESERVE)
        reserve(lambda e: e.get("role") in _FIELD_ROLES and not is_paging_control(e),
                _FIELD_RESERVE)
        reserve(lambda e: e.get("_fresh"), _FRESH_MAX)
        reserve(is_view_control, _VIEW_RESERVE)
        if must and max_elements > len(must):
            room = max_elements - len(must)
            chosen = set(must)
            for x in scored:
                if not room:
                    break
                if id(x[1]) not in chosen:
                    chosen.add(id(x[1]))
                    room -= 1
            kept = [x for x in scored if id(x[1]) in chosen]
    return [el for _, el in kept]


# How far back to look for a label when a control's name is ambiguous. Short
# on purpose: a product's own title sits immediately before its button, and a
# wider window starts pulling in unrelated text.
_CONTEXT_LOOKBACK = 4


def annotate_ambiguous(elements: list[dict]) -> list[dict]:
    """Tag repeated controls with the nearest preceding distinct label.

    A product grid gives every button the bare name "Add to cart", so the
    model has no way to say which one it means. The page ought to solve this
    with aria-label or aria-labelledby, and a bare repeated control is a WCAG
    2.4.4 failure, but real pages frequently do not — so the label has to be
    inferred here.

    The inference is deliberately marked as such when rendered. Per W3C
    AccName, an ancestor or neighbour does NOT contribute to an accessible
    name by proximity, so this is a hint and not a name. It can be wrong, and
    the model has to be able to tell the difference between what the page
    states and what we guessed.

    Sets `_context` on ambiguous elements only. Mutates and returns the list.
    """
    counts = {}
    for el in elements:
        key = (el.get("role", ""), el.get("name", ""))
        counts[key] = counts.get(key, 0) + 1

    for i, el in enumerate(elements):
        # An unnamed control already took its label from the text node beside
        # it, which is a far better hint than anything the look-back finds.
        # Without this guard the two unlabelled checkboxes both got relabelled
        # "(in: Fork me on GitHub)" from the ribbon above them.
        if el.get("_context"):
            continue
        key = (el.get("role", ""), el.get("name", ""))
        if counts.get(key, 0) < 2:
            continue  # unique already; naming it again only adds noise
        # A link's name IS its destination, so two links sharing a name
        # usually share a target and need no help. Annotating them borrowed
        # the PREVIOUS product's title, which is worse than saying nothing.
        if el.get("role") == "link":
            continue
        name = el.get("name", "")
        for j in range(i - 1, max(-1, i - 1 - _CONTEXT_LOOKBACK), -1):
            source = elements[j]
            candidate = source.get("name", "")
            # Only borrow from a link. Links name a destination, so a product
            # title is a real label for the button beneath it. Borrowing from
            # a control instead produces confident nonsense — measured live,
            # product links picked up "(in: Price (high to low))" from a sort
            # dropdown and "(in: Remove)" from the button above them.
            if source.get("role") != "link":
                continue
            if candidate and candidate != name:
                el["_context"] = candidate
                break
    return elements


# Where an unlabelled control's visible label usually sits: a checkbox or
# radio has its words after it ("[x] Remember me"); a text field has them
# before it ("Number: [    ]"). Looking the wrong way picked up the footer
# after a number box and labelled it "(in: Powered by)".
_LABEL_AFTER = {"checkbox", "radio", "switch"}
_LABEL_LINE = re.compile(r'^(\s*)-\s+(?:text|paragraph|strong|emphasis):\s*(.+?)\s*$')


def _neighbour_label(lines: list[str], idx: int, indent: int, role: str) -> str:
    """Text beside an unnamed control, on the side its label normally sits."""
    if role in _LABEL_AFTER:
        window = lines[idx + 1:idx + 3]
    else:
        window = list(reversed(lines[max(0, idx - 2):idx]))
    for look in window:
        m = _LABEL_LINE.match(look)
        if m and len(m.group(1)) == indent:
            return m.group(2).strip('"')[:60]
        if look.strip().startswith("- "):
            break
    return ""


def _group_options(elements: list[dict]) -> list[dict]:
    """Place each dropdown's options directly after the dropdown itself.

    Ranking scores options on their own, so "select Option 2" floated the
    options above the dropdown they belong to and the model saw a loose list
    of choices with nothing to choose them in. Options whose dropdown was not
    shown keep their place.
    """
    shown_ids = {el["_select_id"] for el in elements if "_select_id" in el}
    if not shown_ids:
        return elements
    children: dict = {}
    for el in elements:
        if el.get("_in_select") in shown_ids:
            children.setdefault(el["_in_select"], []).append(el)
    out = []
    for el in elements:
        if el.get("_in_select") in shown_ids:
            continue
        out.append(el)
        out.extend(children.get(el.get("_select_id"), []))
    return out


def mark_new_elements(previous: list[dict], current: list[dict]) -> list[bool]:
    """Compare current elements with previous by (role, name) tuple.

    Returns a list of booleans — True if element is new (not in previous).
    On first page (empty previous), all elements are marked False.
    """
    if not previous:
        return [False] * len(current)

    prev_set = {(el.get("role", ""), el.get("name", "")) for el in previous}
    return [(el.get("role", ""), el.get("name", "")) not in prev_set for el in current]


def enrich_field_state(el: dict) -> str:
    """Build a state string from element attributes.

    Shows validation state (invalid, required) and error descriptions
    inline with the element, so the LLM sees why a field is failing.

    Returns a state string like ' [invalid: "Please enter a valid email"]'
    or empty string if no relevant state.
    """
    parts = []
    raw = el.get("raw", {})

    if raw.get("invalid"):
        error_text = el.get("_error", "")
        if error_text:
            parts.append(f'invalid: "{error_text}"')
        else:
            parts.append("invalid")

    if raw.get("required"):
        parts.append("required")

    if raw.get("checked"):
        parts.append("checked")

    if raw.get("disabled"):
        parts.append("disabled")

    # Returned in place of the basic state string, so anything missing here
    # is lost: "[disabled] [selected]" used to render as just "[disabled]",
    # hiding which option a dropdown currently holds.
    if raw.get("selected"):
        parts.append("selected")

    if raw.get("value"):
        val = raw["value"]
        # The snapshot reports a password box's real contents. Never pass
        # them to a model; say only that the box is filled.
        if _SECRET_NAME.search(el.get("name") or raw.get("name") or ""):
            val = "•" * min(len(val), 8)
        if len(val) > 30:
            val = val[:27] + "..."
        parts.append(f'value="{val}"')

    if not parts:
        return ""
    return " [" + ", ".join(parts) + "]"


# Roles whose text after the colon is what the user typed, not a label.
_VALUE_ROLES = {"textbox", "searchbox", "spinbutton", "combobox"}
_SECRET_NAME = re.compile(r"pass(word|code|phrase)?|pin\b|secret|otp|one[- ]time", re.I)


def _plain_url(raw: str) -> str:
    """A link target as the page has it, from the snapshot's `/url:` line.

    The snapshot is YAML, so a target that starts with `#`, `?`, `&`, `%` or
    another YAML special character, or holds `: ` or ` #`, is written in
    double quotes: `/url: "#"`, `/url: "?page=2"`. The quotes were kept as
    part of the target. A click compares the stored target with the live
    `href`, and `"#"` never equals `#`, so every such link was refused as
    "gone": script-driven links (`href="#"`), same-page anchors and
    query-only links such as "?page=2" or "?sort=new". A target with a space
    in it was also cut at the space.
    """
    raw = (raw or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        try:
            return json.loads(raw)
        except ValueError:
            return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw


def _parse_aria_line(line: str) -> dict | None:
    """Parse one line of ARIA snapshot into a structured dict.

    Examples:
        '- button "Search"' → {"role": "button", "name": "Search"}
        '- combobox "Search with DuckDuckGo"' → {"role": "combobox", "name": "Search with DuckDuckGo"}
        '- heading "Title" [level=1]' → {"role": "heading", "name": "Title", "level": "1"}
        '- checkbox "Agree" [checked]' → {"role": "checkbox", "name": "Agree", "checked": True}
    """
    line = line.strip().lstrip("- ")
    if not line:
        return None

    # Match: role "name" [attributes]...
    match = re.match(r'(\w+)\s*' + QNAME + r'(.*)$', line)
    if match:
        result = {"role": match.group(1), "name": plain_name(match.group(2))}
        rest = match.group(3)
        _apply_aria_attrs(result, _attr_groups(rest))
        # A labelled field that holds text reads `textbox "Username": bob`.
        # The part after the colon was dropped, so a model that typed into a
        # named field could not see its text had landed, and on saucedemo it
        # typed, saw an empty box, and gave up or retyped.
        if result["role"] in _VALUE_ROLES and "value" not in result:
            typed = re.match(r'(?:\s*\[[^\]]+\])*\s*:\s*(.+?)\s*$', rest)
            if typed:
                result["value"] = typed.group(1).strip('"')
        return result

    # Match: role: "value"  — an unnamed control that HAS a value.
    #
    # This is what an input looks like the moment somebody types into it:
    # `- spinbutton` becomes `- spinbutton: "42"`. Matching neither pattern,
    # it was dropped, so a field DISAPPEARED from the element list as soon as
    # it was filled. The model types a value and the box it just used is gone,
    # leaving it no way to confirm the value landed or to correct a typo.
    match = re.match(r'(\w+):\s*"(.*)"\s*((?:\[[^\]]+\]\s*)*)$', line)
    if match:
        result = {"role": match.group(1), "name": "", "value": match.group(2)}
        _apply_aria_attrs(result, _attr_groups(match.group(3)))
        return result

    # The same, with the value unquoted. The snapshot is YAML and quotes a
    # value only when it must (digits, YAML specials), so a field holding
    # plain words reads `- textbox: 321 Maple Avenue`. It matched none of the
    # shapes here and the filled field vanished from the list. Its empty
    # twin (the second street line) was then the only unnamed box listed,
    # the live page had two, and every action on it was refused as
    # ambiguous. Only value-holding roles: `- text: some words` is page
    # text, not a control.
    match = re.match(r'(\w+)((?:\s*\[[^\]]+\])*):\s+(\S.*?)\s*$', line)
    if match and match.group(1) in _VALUE_ROLES:
        result = {"role": match.group(1), "name": "", "value": match.group(3)}
        _apply_aria_attrs(result, _attr_groups(match.group(2)))
        return result

    # Match: role [attributes] (no name), with an optional trailing colon.
    #
    # The snapshot appends ":" to any element that has children, so an
    # unlabelled <select> arrives as "- combobox:". Anchoring to $ without
    # allowing that colon meant EVERY unnamed element with children was
    # dropped — the combobox on the dropdown page never reached the model,
    # only its options did, so there was nothing to select ON.
    #
    # The attribute groups are matched explicitly rather than with a loose
    # `.*` so that a bare text node (`- text: some words`) still fails here,
    # which keeps page-text handling exactly as it was.
    match = re.match(r'(\w+)((?:\s*\[[^\]]+\])*)\s*:?$', line)
    if match:
        # Attributes used to come back as a raw "attrs" string, so
        # `parsed.get("checked")` was always falsey here and an unnamed
        # control rendered without its [checked] state. That matters most for
        # exactly the task these elements exist for: "tick it if it is not
        # already ticked" is unanswerable without the state.
        result = {"role": match.group(1), "name": ""}
        _apply_aria_attrs(result, _attr_groups(match.group(2)))
        return result

    return None


def _attr_groups(rest: str) -> str:
    """Collect EVERY "[...]" group in the remainder into one attr string.

    The old pattern captured a single non-greedy group, so a line carrying two
    of them — `option "Please select an option" [disabled] [selected]` — kept
    "disabled" and silently discarded "selected". Selection state is the whole
    answer to "did my choice land", so losing it left the model unable to tell
    a successful select from a no-op.
    """
    return ", ".join(re.findall(r'\[([^\]]+)\]', rest or ""))


def _apply_aria_attrs(result: dict, attrs_str: str) -> None:
    """Parse attributes: [checked], [disabled], [level=1], [value="text"]."""
    if not attrs_str:
        return
    for attr in attrs_str.split(", "):
        attr = attr.strip()
        if "=" in attr:
            k, v = attr.split("=", 1)
            result[k] = v.strip('"')
        else:
            result[attr] = True


def extract_aria(page, max_elements: int = None, max_headings: int = None, task: str = "", previous_elements: list = None, mode: str = "navigate", _shown_out: list = None, element_filter=None, snapshot: "PageSnapshot | None" = None, refs=None, row_labels: bool = True, dom_order: bool = False, known_before: set = None, _all_out: set = None) -> str:
    """Extract page content via ARIA accessibility tree.

    Returns a numbered element map similar to DOMExtractor but using
    ARIA roles and names instead of HTML tags and selectors.

    Modes:
      "navigate" — default, current behaviour unchanged.
      "form" — inputs sorted first, max_elements=20, max_headings=5.
      "content" — delegates to extract_aria_content() (text only, no numbered elements).

    row_labels: label repeated controls from the row they sit in (dom/rows.py).
    dom_order: list the chosen elements in page order, not ranking order. A
    calling agent reads the list as a page; the navigator's small model has
    always been given ranking order, so this is off unless asked for.

    element_filter, if given, receives the chosen elements before they are
    numbered and returns the ones to keep. Filtering after numbering shifted
    every later element down one slot, so [5] resolved to what was shown as [6].

    This is what a screen reader sees — clean, structured, legally protected.
    """
    if mode not in ("navigate", "form", "content"):
        raise ValueError(f"Invalid mode: {mode!r} — expected 'navigate', 'form', or 'content'")

    # Content mode: delegate entirely to the content extractor
    if mode == "content":
        return extract_aria_content(page, snapshot=snapshot)

    title = snapshot.title() if snapshot else page_title(page)
    url = page.url

    try:
        # A crashed page never answers; without the timeout get_state hung
        # until the task deadline. 20 s is far above any real snapshot.
        aria_text = snapshot.aria() if snapshot else read_aria(page)
    except Exception as e:
        if "different thread" in str(e):
            # Playwright's sync API is single-threaded. Falling back to the
            # DOM extractor here hid the mistake and left the connection
            # wedged, so later calls hung instead of this one failing.
            raise RuntimeError(
                "Fantoma was called from a different thread than the one that "
                "started the browser. Playwright's sync API cannot be shared "
                "across threads: use one Fantoma per thread.") from e
        log.warning("ARIA snapshot failed: %s — falling back to DOM", e)
        return ""

    # Parse snapshot into elements
    lines = aria_text.split("\n")
    interactive = []
    headings = []

    # Landmark tracking: detect ARIA landmarks and tag child elements
    current_landmark = None       # e.g. "form: Login"
    landmark_indent = -1          # indent level of current landmark line

    # The dropdown whose options are being read, so the dropdown can report
    # which option it holds and each option knows it belongs to one.
    current_select = None
    select_indent = -1

    # Table columns, so an unlabelled box in a grid row can say which column
    # it is in. A row of "Title" and "Number" boxes read as two identical
    # `textbox ""` and the model typed the tracking number into the wrong one
    # or gave up. Headers are the latest row of columnheaders in the current
    # table; cells are counted along the current row.
    col_heads: list = []
    cell_no = -1
    cell_indent = -1
    # A menu the page drew from plain list items (Magento's grid "Actions":
    # <span>Update attributes</span> inside <li>, with a click handler and
    # no role). The snapshot gives only `listitem: Update attributes`, which
    # was skipped as structure, so the menu opened and nothing in it could be
    # clicked. Only a list that sits right after a button, the shape of a
    # menu the button just opened, is read this way: an ordinary bullet list
    # of text stays page text.
    popup_indent = -1

    for idx, line in enumerate(lines):
        # Measure indent before parsing — needed for landmark scope tracking
        stripped = line.lstrip()
        indent = len(line) - len(stripped)

        rm = re.match(r'^-\s+(table|grid|treegrid|row|columnheader|rowheader|cell|gridcell)\b', stripped)
        if rm:
            kind = rm.group(1)
            if kind in ("table", "grid", "treegrid"):
                col_heads = []
            elif kind == "row":
                cell_no, cell_indent = -1, -1
            elif kind == "columnheader":
                cell_no += 1
                if cell_no == 0:
                    col_heads = []
                hm = re.match(r'^-\s+columnheader\s+' + QNAME, stripped)
                col_heads.append(plain_name(hm.group(1)) if hm else "")
            else:
                cell_no += 1
                cell_indent = indent
        elif cell_indent >= 0 and indent <= cell_indent:
            cell_indent = -1

        # Check if indent has dropped out of the current landmark scope
        if current_landmark is not None and indent <= landmark_indent:
            current_landmark = None
            landmark_indent = -1

        # Detect landmark roles from the raw line BEFORE _parse_aria_line
        # Format: "- navigation "Main nav":" or "- form "Login":" (colon = has children)
        landmark_match = re.match(r'^-\s+(\w+)(?:\s+' + QNAME + r')?', stripped)
        if landmark_match:
            lm_role = landmark_match.group(1)
            if lm_role in LANDMARK_ROLES:
                lm_name = plain_name(landmark_match.group(2))
                current_landmark = f"{lm_role}: {lm_name}" if lm_name else lm_role
                landmark_indent = indent
                continue  # Don't parse this line as an interactive element

        if current_select is not None and indent <= select_indent:
            current_select = None

        # A link's destination arrives as a child line. It is the one signal
        # that tells a "Fork me on GitHub" ribbon (another site) apart from a
        # link the task is about, so keep it on the link it belongs to.
        url_match = re.match(r'^-\s+/url:\s*(.*?)\s*$', stripped)
        if url_match:
            if interactive and interactive[-1]["role"] == "link" and "_url" not in interactive[-1]:
                interactive[-1]["_url"] = _plain_url(url_match.group(1))
            continue

        if popup_indent >= 0 and indent <= popup_indent and not stripped.startswith("- list"):
            popup_indent = -1
        if re.match(r'^-\s+list:\s*$', stripped) and idx > 0:
            prev = lines[idx - 1]
            if (len(prev) - len(prev.lstrip()) == indent
                    and re.match(r'^-\s+button\b', prev.lstrip())):
                popup_indent = indent
                continue
        if popup_indent >= 0 and indent == popup_indent + 2:
            item = re.match(r'^-\s+listitem:\s+(.+?)\s*$', stripped)
            label = _plain_url(item.group(1)) if item else ""
            if label and len(label) <= 60:
                interactive.append({
                    "role": "listitem", "name": label, "state": "",
                    "raw": {"role": "listitem", "name": label},
                    "_landmark": current_landmark,
                })
                continue

        parsed = _parse_aria_line(line)
        if not parsed:
            continue

        role = parsed["role"]
        name = parsed.get("name", "")

        if role in SKIP_ROLES:
            continue

        if role == "option" and current_select is not None:
            current_select.setdefault("_options", []).append(name)
            if parsed.get("selected"):
                current_select["_selected"] = name

        if role == "heading" and name:
            level = parsed.get("level", "")
            headings.append(f"  (h{level}) {name}" if level else f"  {name}")
            continue

        if role == "text" and name:
            # Key page text — include if short
            if len(name) < 100:
                headings.append(f"  {name}")
            continue

        if role in INTERACTIVE_ROLES and (name or role in UNNAMED_OK_ROLES):
            state = ""
            if parsed.get("checked"):
                state = " [checked]"
            elif parsed.get("disabled"):
                state = " [disabled]"
            elif parsed.get("value"):
                shown = parsed["value"]
                if _SECRET_NAME.search(name or ""):
                    shown = "•" * min(len(shown), 8)
                state = f' (value: "{shown}")'
            # Appended rather than folded into the chain above: an option can
            # be disabled AND selected, and "which one is selected" is the only
            # feedback the model gets that a select actually took effect. With
            # it missing, a successful selection looked identical to a failed
            # one, so the agent kept re-trying a choice it had already made.
            if parsed.get("selected"):
                state += " [selected]"

            # An unnamed control carries no clue about which one it is, and
            # these pages put the label in the text node immediately after
            # it ("- checkbox" then "- text: checkbox 1"). Borrow that as a
            # hint only: per W3C AccName a neighbour does not contribute to
            # the accessible name, so it renders as "(in: ...)" and never as
            # the name itself.
            # Matched here rather than via _parse_aria_line because the
            # snapshot writes bare text as `- text: checkbox 1`, which fits
            # neither of that parser's shapes. Widening it globally would
            # start feeding every stray text node into page text and change
            # read output on every site, which is not a trade worth making
            # for a label.
            inferred = ""
            if not name:
                inferred = _neighbour_label(lines, idx, indent, role)
                if (not inferred and cell_indent >= 0 and indent > cell_indent
                        and 0 <= cell_no < len(col_heads)):
                    inferred = col_heads[cell_no][:60]

            el = {
                "role": role,
                "name": name,
                "state": state,
                "raw": parsed,
                "_landmark": current_landmark,
                **({"_context": inferred} if inferred else {}),
            }
            if role == "option" and current_select is not None:
                el["_in_select"] = current_select["_select_id"]
            interactive.append(el)
            if role in ("combobox", "listbox") and stripped.rstrip().endswith(":"):
                el["_select_id"] = len(interactive)
                current_select = el
                select_indent = indent

    # Form mode: override caps and sort inputs to the top
    if mode == "form":
        _max_el = max_elements or 20
        _max_hd = max_headings or 5
        # Sort: textbox/combobox/searchbox first, then others
        input_roles = {"textbox", "combobox", "searchbox"}
        inputs = [el for el in interactive if el["role"] in input_roles]
        others = [el for el in interactive if el["role"] not in input_roles]
        interactive = inputs + others
    else:
        _max_el = max_elements or MAX_ELEMENTS
        _max_hd = max_headings or MAX_HEADINGS

    # Build output
    output = []
    output.append(f"Page: {title}")
    output.append(f"URL: {url}")
    output.append("")

    # Scroll context hints
    scroll_info = get_scroll_info(page)
    above_hint, below_hint = format_scroll_hints(scroll_info)
    if above_hint:
        output.append(above_hint)
        output.append("")

    # What the page is saying right now ("You logged out", "Wrong password").
    # It used to be lost: the box's Close link was listed and its words were not.
    from fantoma.dom.messages import page_messages
    messages = page_messages(page)
    if messages:
        output.append("Messages:")
        for m in messages:
            output.append(f"  {m}")
        output.append("")

    # Star ratings and swatches with hidden inputs: say which one is chosen.
    from fantoma.dom.hidden_choices import hidden_choices
    chosen = hidden_choices(page)
    if chosen:
        output.append("Chosen options:")
        for c in chosen:
            output.append(f"  {c}")
        output.append("")

    if interactive:
        # Deliberately NOT deduplicated. Every element here is an interactive
        # control, and repeated controls are almost always distinct targets:
        # a product grid has one "Add to cart" per product, a results list one
        # "Download" per row. Collapsing them by (role, name) kept only the
        # first, which made "add the third item to the cart" impossible to
        # express — measured live on a six-product page, where five of the six
        # buttons were deleted before the model ever saw them.
        #
        # No major framework dedupes here: Playwright MCP assigns a ref per
        # element by DOM position, and Vercel's agent-browser documents the
        # same case as two entries, @e2 and @e3. Repetition noise is already
        # handled by _is_nav_noise() scoring and by prune_elements() capping
        # the list, so dedup was redundant as well as destructive.

        # Form mode: sort to keep inputs on top
        if mode == "form":
            input_roles = {"textbox", "combobox", "searchbox"}
            inputs = [el for el in interactive if el["role"] in input_roles]
            others = [el for el in interactive if el["role"] not in input_roles]
            interactive = inputs + others

        # Before pruning, so a product's title is still present to label its
        # button even if the title itself is pruned away.
        annotate_ambiguous(interactive)

        # Which of the identically-named controls this is, in DOM order.
        # Resolution used get_by_role(...).first, so every one of six "Add to
        # cart" buttons resolved to the first product no matter which index
        # the model picked. Recorded here, while the list is still in DOM
        # order — pruning reorders it moments later.
        seen_sig: dict = {}
        for el in interactive:
            sig = (el.get("role", ""), el.get("name", ""))
            el["_ordinal"] = seen_sig.get(sig, 0)
            seen_sig[sig] = el["_ordinal"] + 1
        # How many look-alikes there were. A later change in this number is
        # what tells the resolver that position alone no longer identifies
        # the element (see dom/refs.py).
        for el in interactive:
            el["_same"] = seen_sig[(el.get("role", ""), el.get("name", ""))]

        sigs = {(el.get("role", ""), el.get("name", "")) for el in interactive}
        if _all_out is not None:
            _all_out.update(sigs)
        if known_before:
            fresh = [el for el in interactive
                     if (el.get("role", ""), el.get("name", "")) not in known_before]
            if 0 < len(fresh) <= _FRESH_MAX:
                for el in fresh:
                    el["_fresh"] = True

        # A little headroom so the filter below can drop a few and still
        # leave a full list.
        _pool = _max_el + 5 if element_filter else _max_el

        def _cut():
            if mode != "form" and (task or len(interactive) > _max_el):
                picked = prune_elements(interactive, task, _pool, page_url=url)
            else:
                picked = interactive[:_pool]
            if element_filter:
                picked = element_filter(picked)
                if len(picked) > _max_el:
                    # Cut by rank again, not from the tail: the tail is where
                    # the controls kept on purpose sit (paging, fields,
                    # sorting), and a plain slice dropped exactly those.
                    picked = prune_elements(picked, task, _max_el, page_url=url)
            return picked[:_max_el]

        shown = _cut()
        # After the ordinals, so a label is given to the right look-alike.
        # It replaces the guess from the link above where the row has one. After
        # pruning, and only for look-alikes with a member on the list: each
        # group is one call into the page, and on a page of 1,400 controls
        # twelve of them cost 1.5 s for labels nobody was shown.
        if row_labels:
            before = [el.get("_context") for el in interactive]
            annotate_rows(page, interactive, snapshot,
                          only={(el.get("role", ""), el.get("name", "")) for el in shown})
            # The cut above ranked the look-alikes without knowing their
            # rows: a profile page with 25 posts has 25 "Edit" links, and the
            # one for the post the task names was dropped with the rest
            # (2026-12-08). Now that each says which row it is in, cut again
            # so the named row's controls are on the list.
            if (task and mode != "form" and len(interactive) > len(shown)
                    and before != [el.get("_context") for el in interactive]):
                shown = _cut()
        if dom_order and mode != "form":
            where = {id(el): n for n, el in enumerate(interactive)}
            shown.sort(key=lambda el: where.get(id(el), 0))
        shown = _group_options(shown)

        new_flags = mark_new_elements(previous_elements or [], shown)

        # Hand back the very elements that were numbered. Re-parsing them out
        # of the rendered text loses _ordinal and _context, and any mismatch
        # between what was numbered and what is resolved is a wrong click.
        # Stamp the number each element is rendered with. Callers resolve
        # by it (form_login, browser_tool), and the re-parsed dicts this
        # replaced carried it — without it, field lookup silently returns
        # nothing and a login fills no fields at all. With a registry the
        # number follows the element across reads instead of its position.
        for i, el in enumerate(shown):
            el["index"] = i
        if refs is not None:
            refs.assign(shown, url)
        if _shown_out is not None:
            _shown_out.extend(shown)

        output.append(f"Elements ({len(shown)} of {len(interactive)}):")

        # Group elements by landmark for output
        groups = []  # list of (landmark_label, [(global_idx, el, new_flag)])
        current_group_label = None
        current_group_items = []

        for pos, el in enumerate(shown):
            i = el["index"]
            landmark = el.get("_landmark")
            label = landmark if landmark else None
            if label != current_group_label:
                if current_group_items:
                    groups.append((current_group_label, current_group_items))
                current_group_label = label
                current_group_items = []
            current_group_items.append((i, el, new_flags[pos]))

        if current_group_items:
            groups.append((current_group_label, current_group_items))

        for label, items in groups:
            if label:
                output.append(f"\n[{label}]")
            elif any(lbl is not None for lbl, _ in groups):
                # Only show [Other] if there are landmark groups too
                output.append("\n[Other]")
            for idx, el, is_new in items:
                prefix = "*" if is_new else ""
                state = enrich_field_state(el) or el["state"]
                ctx = el.get("_context")
                # "in:" marks this as inferred from page order, not an
                # accessible name the page actually provides.
                hint = f' (in: {ctx})' if ctx else ""
                # A dropdown's own name says nothing about its value. Without
                # this the model cannot tell whether its choice already took.
                if el.get("_selected"):
                    hint += f' (selected: "{el["_selected"]}")'
                elif el.get("_options") and el["role"] == "combobox":
                    hint += f' ({len(el["_options"])} options)'
                output.append(
                    f'{prefix}[{idx}] {el["role"]} "{el["name"]}"{state}{hint}'
                )
    else:
        output.append("Elements: none found")

    if headings:
        output.append("")
        output.append("Page text:")
        for h in headings[:_max_hd]:
            output.append(h)

    if below_hint:
        output.append("")
        output.append(below_hint)

    return "\n".join(output)


def extract_aria_content(page, snapshot: "PageSnapshot | None" = None) -> str:
    """Extract page content for data extraction — strips navigation UI, keeps content.

    Used when the goal is to READ data from the page (extract emails, products, etc.)
    rather than NAVIGATE it (click buttons, fill forms).

    Differences from extract_aria:
    - Filters out navigation buttons, menus, toolbars
    - Higher caps on headings and text (30 vs 10)
    - Includes all text nodes, not just short ones
    - Groups content by ARIA regions/landmarks when available
    """
    title = snapshot.title() if snapshot else page_title(page)
    url = page.url

    try:
        aria_text = snapshot.aria() if snapshot else read_aria(page, timeout_ms=30000)
    except Exception as e:
        log.warning("ARIA content snapshot failed: %s", e)
        return ""

    if not aria_text or len(aria_text.strip()) < 10:
        return ""

    lines = aria_text.split("\n")
    content_items = []
    current_region = None

    for line in lines:
        # Text-bearing roles arrive as `- paragraph: some words`, unquoted.
        # _parse_aria_line matches neither that nor the named form, so every
        # paragraph, list item and footer on the page was dropped and read
        # mode returned headings and links only. The words ARE the content.
        text_match = _TEXT_LINE.match(line)
        if text_match:
            text = text_match.group(2).strip()
            if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
                text = text[1:-1]
            if text:
                content_items.append(f"  [{current_region}] {text}" if current_region
                                     else f"  {text}")
            continue

        parsed = _parse_aria_line(line)
        if not parsed:
            # Check for raw region markers in the ARIA snapshot
            stripped = line.strip().lstrip("- ")
            if stripped.startswith("region ") and '"' in stripped:
                region_name = stripped.split('"')[1]
                if not _is_nav_noise(region_name):
                    current_region = region_name
            continue

        role = parsed["role"]
        name = parsed.get("name", "")

        if not name:
            continue

        # Skip structural roles
        if role in SKIP_ROLES:
            continue

        # Skip navigation noise
        if role in INTERACTIVE_ROLES and _is_nav_noise(name):
            continue

        # Include headings (primary content signals)
        if role == "heading":
            level = parsed.get("level", "")
            prefix = f"(h{level}) " if level else ""
            if current_region:
                content_items.append(f"  [{current_region}] {prefix}{name}")
            else:
                content_items.append(f"  {prefix}{name}")
            continue

        # A table row's name is its cells joined ("Basic $10"), which is the
        # compact form of the row. The cells beneath repeat it piece by piece.
        if role == "row":
            content_items.append(f"  {name}")
            continue
        if role in ("cell", "gridcell", "columnheader", "rowheader"):
            continue

        # Include text nodes (the actual content)
        if role in ("text", "paragraph", "listitem", "blockquote", "caption",
                    "term", "definition", "note", "status", "alert"):
            if current_region:
                content_items.append(f"  [{current_region}] {name}")
            else:
                content_items.append(f"  {name}")
            continue

        # Include links and buttons only if they look like content (not nav)
        if role in ("link", "button") and not _is_nav_noise(name):
            # Content links are typically longer or descriptive
            if len(name) > 15 or role == "link":
                content_items.append(f"  {role}: {name}")

    # Build output — content only, no element numbers (not for clicking)
    output = [f"Page: {title}", f"URL: {url}", "", "Page content:"]

    for item in content_items[:MAX_CONTENT_ELEMENTS]:
        output.append(item)

    if not content_items:
        output.append("  (no content found)")

    return "\n".join(output)


class AccessibilityExtractor:
    """ARIA-based element extraction — screen reader mode.

    Uses Playwright's ARIA snapshot for cleaner, more structured data.
    Falls back to DOMExtractor when ARIA tree is empty.
    """

    def __init__(self, max_elements: int = None, max_headings: int = None):
        self._last_interactive: list[dict] = []
        # Every control on the page as the last step saw it, and as this step
        # first saw it, so what an action brought up can be told apart. A step
        # starts at begin_step(); reads an action makes on its own account
        # fall inside a step and do not move the line.
        self._seen_before = None     # (address, mode, {(role, name)}) from the last step
        self._seen_first = None      # the same, from this step's first read
        self._max_elements = max_elements
        self._max_headings = max_headings
        self._step: PageSnapshot | None = None
        # Element numbers that outlive a single read. See dom/refs.py.
        self.refs = RefRegistry()
        self.last_miss: tuple | None = None   # (number, status) of the last failed lookup
        # Item labels read from the page (dom/rows.py). Off restores the
        # labels the navigator's model was measured with.
        self.row_labels = True

    def reset_refs(self) -> None:
        """Start a new task: forget every element number."""
        self.refs.reset()
        self.last_miss = None

    # -- step-scoped read cache -------------------------------------------
    # The navigator arms a snapshot at the start of a step and invalidates it
    # after every action. Outside a step nothing is cached, so other callers
    # (agent.py, fast path, tools) behave exactly as before.

    def begin_step(self, page, turn: bool = False) -> PageSnapshot:
        """Start a fresh step snapshot for page.

        turn: this is the start of a new step of the caller's own loop (the
        agent's), so what the page held at the last such step becomes the
        "before" that newly appeared controls are told apart from.
        """
        self._step = PageSnapshot(page)
        if turn:
            self._seen_before, self._seen_first = self._seen_first, None
        return self._step

    def invalidate(self) -> None:
        """Drop cached reads. Call before and after any action or navigation."""
        if self._step is not None:
            self._step.invalidate()

    def end_step(self) -> None:
        self._step = None

    def _snap_for(self, page) -> "PageSnapshot | None":
        snap = self._step
        if snap is not None and snap.is_valid_for(page):
            return snap
        return None

    def extract(self, page, task: str = "", mode: str = "navigate",
                max_elements: int = None, dom_order: bool = False) -> str:
        """Extract page via ARIA tree. Falls back to DOM if empty.

        mode: "navigate" (default), "form", or "content".
        max_elements: cap for this read only (default: the extractor's).
        dom_order: list in page order (see extract_aria).
        """
        # Content mode: delegate to extract_content, no interactive caching needed
        if mode == "content":
            return self.extract_content(page)

        previous = list(self._last_interactive)  # copy before overwriting
        self.refs.begin_read()
        shown: list = []
        snap = self._snap_for(page)
        try:
            here = page.url
        except Exception:
            here = ""
        if not isinstance(here, str):
            here = ""
        before = self._seen_before
        known = (before[2] if before and here and before[:2] == (here, mode) else None)
        all_now: set = set()
        result = extract_aria(page, max_elements or self._max_elements, self._max_headings,
                              task=task, previous_elements=previous, mode=mode,
                              _shown_out=shown, snapshot=snap, refs=self.refs,
                              row_labels=self.row_labels, dom_order=dom_order,
                              known_before=known, _all_out=all_now,
                              element_filter=lambda els: self._filter_occluded(page, els))
        if self._seen_first is None and all_now:
            self._seen_first = (here, mode, all_now)
        from fantoma.dom.frames import collect_all_frame_elements
        main_empty = not result or "Elements: none found" in result
        # A page whose only controls sit inside an iframe (embedded login,
        # card form, consent widget) used to fall to the DOM extractor
        # before the frames were looked at, and reported nothing to click.
        if not main_empty or page.frames[1:]:
            iframe_elements = (snap.memo("frames", lambda: collect_all_frame_elements(page))
                               if snap else collect_all_frame_elements(page))
        else:
            iframe_elements = []
        if main_empty and not iframe_elements:
            log.debug("ARIA tree empty — falling back to DOM extraction")
            self._last_interactive = []
            from fantoma.dom.extractor import DOMExtractor
            fallback = DOMExtractor()
            return fallback.extract(page)

        # Cache the elements exactly as numbered, so index N resolves to the
        # element the model saw as [N]. Falls back to re-parsing the text if
        # nothing came back, which keeps older callers working.
        # Occluded elements were filtered out BEFORE numbering (see
        # element_filter), so position N here is exactly what was shown as [N].
        self._last_interactive = [] if main_empty else (shown or self._parse_interactive_from_output(result))

        # Merge iframe elements
        if iframe_elements:
            self.refs.assign(iframe_elements, page.url)
            self._last_interactive.extend(iframe_elements)
            iframe_section = [f"\nIframe elements ({len(iframe_elements)}):"]
            for el in iframe_elements:
                frame_tag = f" [{el['_frame']}]" if el.get("_frame") else ""
                iframe_section.append(
                    f'[{el["index"]}] {el["role"]} "{el["name"]}"{el["state"]}{frame_tag}'
                )
            result = result + "\n".join(iframe_section)

        return result

    def _filter_occluded(self, page, elements: list[dict]) -> list[dict]:
        """Remove elements that are visually hidden behind other elements (e.g. modals).

        Uses document.elementFromPoint() to check whether each element is actually
        on top at its centre coordinates. Elements outside the viewport or that
        cannot be located are assumed visible and kept. On any JS error the full
        list is returned unchanged.
        """
        # Takes ONE argument: page.evaluate passes a single value, so the old
        # (role, name) signature raised TypeError on every call and the filter
        # silently kept everything.
        #
        # "Covered" means covered by an overlay: the element on top at its
        # centre sits inside a fixed/sticky layer or a modal dialog that does
        # not also contain the control. A label drawn over a styled checkbox,
        # or a zero-size native input behind a custom widget, is NOT hidden
        # from a keyboard user, and dropping it would remove the only control.
        _JS = """
        (queries) => {
            const IMPLICIT = {A: 'link', BUTTON: 'button', SELECT: 'combobox',
                              TEXTAREA: 'textbox', SUMMARY: 'button'};
            const INPUT = {checkbox: 'checkbox', radio: 'radio', button: 'button',
                           submit: 'button', reset: 'button', search: 'searchbox',
                           range: 'slider', number: 'spinbutton'};
            const roleOf = (el) => el.getAttribute('role') || (el.tagName === 'INPUT'
                ? (INPUT[(el.type || '').toLowerCase()] || 'textbox') : IMPLICIT[el.tagName] || '');
            const nameOf = (el) => (el.getAttribute('aria-label') ||
                (el.labels && el.labels[0] ? el.labels[0].textContent : '') ||
                el.textContent || el.value || '').replace(/\\s+/g, ' ').trim();
            // One pass over the document for every query, instead of one
            // full scan per element.
            const wanted = new Set(queries.map(q => q[0] + '\\u0000' + q[1]));
            const buckets = new Map();
            for (const el of document.querySelectorAll('*')) {
                const role = roleOf(el);
                if (!role) continue;
                const key = role + '\\u0000' + nameOf(el);
                if (!wanted.has(key)) continue;
                if (!buckets.has(key)) buckets.set(key, []);
                buckets.get(key).push(el);
            }
            const onTop = (el) => {
                if (!el) return true;
                const rect = el.getBoundingClientRect();
                if (rect.width === 0 || rect.height === 0) return true;
                const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
                if (cx < 0 || cy < 0 || cx > innerWidth || cy > innerHeight) return true;
                const top = document.elementFromPoint(cx, cy);
                if (!top || el === top || el.contains(top) || top.contains(el)) return true;
                for (let n = top; n && n !== document.body; n = n.parentElement) {
                    const cs = getComputedStyle(n);
                    const layer = cs.position === 'fixed' || cs.position === 'sticky'
                        || n.getAttribute('aria-modal') === 'true' || n.tagName === 'DIALOG';
                    if (layer) return n.contains(el);
                }
                return true;
            };
            return queries.map(q => {
                try {
                    const list = buckets.get(q[0] + '\\u0000' + q[1]) || [];
                    return onTop(list[q[2]] || null);
                } catch (e) { return true; }
            });
        }
        """
        # All named elements are checked in ONE evaluate. Any failure keeps
        # every element: hiding a real control is worse than showing one.
        try:
            named = [el for el in elements if el.get("name")]
            if not named:
                return elements
            answers = safe_evaluate(
                page, _JS,
                [[el["role"], el["name"], el.get("_ordinal", 0)] for el in named],
                label="occlusion check")
            if not isinstance(answers, list) or len(answers) != len(named):
                return elements
            covered = {id(el) for el, ok in zip(named, answers) if ok is False}
            for el in named:
                if id(el) in covered:
                    log.debug("paint-order: hiding occluded %s %r", el["role"], el["name"])
            return [el for el in elements if id(el) not in covered]
        except Exception as e:
            log.warning("paint-order filtering failed: %s — returning all elements", e)
            return elements

    def extract_content(self, page) -> str:
        """Extract page content only — for data extraction, not navigation.

        Priority:
        1. JSON-LD schema.org structured data (recipe pages, article pages)
        2. Recipe card list (search/listing pages)
        3. ARIA content extraction
        4. Raw page inner_text fallback
        """
        snap = self._snap_for(page)
        if snap is not None:
            return snap.memo("content", lambda: self._extract_content_uncached(page, snap))
        return self._extract_content_uncached(page, None)

    def _extract_content_uncached(self, page, snap) -> str:
        # 1. Try JSON-LD structured data
        structured = self._extract_jsonld(page)
        if structured:
            return structured

        # 2. Try recipe card list (search/listing pages)
        cards = self._extract_recipe_cards(page)
        if cards:
            return cards

        # 3. ARIA content extraction
        result = extract_aria_content(page, snapshot=snap)
        if result and "(no content found)" not in result:
            return result

        # 4. Fallback: raw page text
        try:
            text = page.inner_text("body")[:4000]
            return f"Page: {page_title(page)}\nURL: {page.url}\n\nPage content:\n{text}"
        except Exception:
            return ""

    def _extract_jsonld(self, page) -> str:
        """Extract and summarise schema.org JSON-LD from the page."""
        try:
            items = safe_evaluate(page, """() => {
                const scripts = document.querySelectorAll('script[type="application/ld+json"]');
                return Array.from(scripts).map(s => {
                    try { return JSON.parse(s.textContent); } catch(e) { return null; }
                }).filter(Boolean);
            }""")
        except Exception:
            return ""

        if not items:
            return ""

        # Flatten — some sites wrap JSON-LD in an array at the top level
        flat = []
        for item in items:
            if isinstance(item, list):
                flat.extend(item)
            elif isinstance(item, dict):
                flat.append(item)
        items = flat

        parts = []
        for item in items:
            if not isinstance(item, dict):
                continue
            types = item.get("@type", [])
            if isinstance(types, str):
                types = [types]

            if "Recipe" in types:
                lines = [f"Recipe: {item.get('name', '')}"]
                if item.get("description"):
                    lines.append(f"Description: {item['description'][:200]}")
                agg = item.get("aggregateRating", {})
                if agg:
                    count = agg.get('reviewCount') or agg.get('ratingCount') or '?'
                    lines.append(f"Rating: {agg.get('ratingValue', '?')}/5 ({count} reviews)")
                if item.get("prepTime"):
                    lines.append(f"Prep time: {item['prepTime']}")
                if item.get("cookTime"):
                    lines.append(f"Cook time: {item['cookTime']}")
                if item.get("totalTime"):
                    lines.append(f"Total time: {item['totalTime']}")
                if item.get("recipeYield"):
                    lines.append(f"Servings: {item['recipeYield']}")
                nutrition = item.get("nutrition", {})
                if nutrition.get("calories"):
                    lines.append(f"Calories: {nutrition['calories']}")
                ingredients = item.get("recipeIngredient", [])
                if ingredients:
                    lines.append(f"Ingredients ({len(ingredients)}):")
                    for ing in ingredients[:20]:
                        lines.append(f"  - {ing}")
                instructions = item.get("recipeInstructions", [])
                if instructions:
                    lines.append(f"Instructions ({len(instructions)} steps):")
                    for i, step in enumerate(instructions[:10], 1):
                        text = step.get("text", step) if isinstance(step, dict) else step
                        lines.append(f"  {i}. {str(text)[:150]}")
                parts.append("\n".join(lines))

            elif any(t in types for t in ("Article", "NewsArticle", "BlogPosting", "ScholarlyArticle")):
                lines = [f"Article: {item.get('headline') or item.get('name', '')}"]
                if item.get("description"):
                    lines.append(f"Description: {item['description'][:300]}")
                if item.get("datePublished"):
                    lines.append(f"Published: {item['datePublished']}")
                if item.get("dateModified"):
                    lines.append(f"Modified: {item['dateModified']}")
                author = item.get("author", {})
                if isinstance(author, dict) and author.get("name"):
                    lines.append(f"Author: {author['name']}")
                elif isinstance(author, list):
                    names = [a.get("name", "") for a in author if isinstance(a, dict)]
                    if names:
                        lines.append(f"Authors: {', '.join(names)}")
                parts.append("\n".join(lines))

            elif "LocalBusiness" in types or "Restaurant" in types:
                lines = [f"Business: {item.get('name', '')}"]
                if item.get("address"):
                    addr = item["address"]
                    if isinstance(addr, dict):
                        lines.append(f"Address: {addr.get('streetAddress', '')} {addr.get('addressLocality', '')}")
                agg = item.get("aggregateRating", {})
                if agg:
                    count = agg.get('reviewCount') or agg.get('ratingCount') or '?'
                    lines.append(f"Rating: {agg.get('ratingValue', '?')}/5 ({count} reviews)")
                if item.get("telephone"):
                    lines.append(f"Phone: {item['telephone']}")
                parts.append("\n".join(lines))

            elif "Product" in types:
                lines = [f"Product: {item.get('name', '')}"]
                if item.get("description"):
                    lines.append(f"Description: {item['description'][:200]}")
                agg = item.get("aggregateRating", {})
                if agg:
                    count = agg.get('reviewCount') or agg.get('ratingCount') or '?'
                    lines.append(f"Rating: {agg.get('ratingValue', '?')}/5 ({count} reviews)")
                offers = item.get("offers", {})
                if isinstance(offers, dict) and offers.get("price"):
                    lines.append(f"Price: {offers.get('priceCurrency', '')} {offers['price']}")
                parts.append("\n".join(lines))

            elif "ItemList" in types or "BreadcrumbList" in types:
                pass  # Skip non-content lists

        return "\n\n".join(parts) if parts else ""

    def _extract_recipe_cards(self, page) -> str:
        """Extract recipe cards from search/listing pages."""
        try:
            url = page.url
            # Only run on pages that look like search/listing/collection pages
            if not any(x in url for x in ["/search", "/recipes/", "?q=", "category", "collection"]):
                return ""

            cards = safe_evaluate(page, """() => {
                const results = [];
                const seen = new Set();
                document.querySelectorAll('a[href*="/recipe/"]').forEach(a => {
                    const href = a.href;
                    if (seen.has(href)) return;
                    seen.add(href);
                    const text = a.innerText?.trim().replace(/\\s+/g, ' ');
                    if (text && text.length > 5 && text.length < 250) {
                        results.push(href + ' | ' + text);
                    }
                });
                return results.slice(0, 20);
            }""")
        except Exception:
            return ""

        if not cards:
            return ""

        lines = [f"Search results on {page.url}:", ""]
        for card in cards:
            lines.append(f"  {card}")
        return "\n".join(lines)

    def _element(self, number) -> Optional[dict]:
        """The listed element carrying this number, or None.

        Numbers are stamped on the elements (el["index"]). A list set by hand
        without them is addressed by position, as it always was.
        """
        els = self._last_interactive
        if any("index" in el for el in els):
            return next((el for el in els if el.get("index") == number), None)
        if isinstance(number, int) and 0 <= number < len(els):
            return els[number]
        return None

    def signature(self, index: int):
        """Return (role, name) for an element number, or None. Used by the
        action cache to record a replayable, index-free target."""
        el = self._element(index)
        if el is None:
            ref = self.refs.get(index)
            return (ref.role, ref.name) if ref else None
        return el.get("role", ""), el.get("name", "")

    def describe(self, index: int) -> str:
        """An element as it was listed: role "name" (in: its item). "" if unknown.

        Used for the record of actions taken, where a bare number means
        nothing once the page has moved on.
        """
        el = self._element(index)
        if el is None:
            sig = self.signature(index)
            return f'{sig[0]} "{sig[1]}"' if sig else ""
        ctx = el.get("_context")
        return f'{el.get("role", "")} "{el.get("name", "")}"' + (f" (in: {ctx})" if ctx else "")

    def find_index_for_target(self, index: int, target: str):
        """Return the number of the control belonging to `target`, if different.

        A repeated control ("Add to cart") tells a model nothing about which
        item it acts on, and weak models take the first match — measured live,
        asked for the Fleece Jacket the agent added the first product on the
        page. The item each control belongs to is already known here, so the
        right control can be resolved in code rather than hoped for in a prompt.

        Returns None when there is nothing to correct: no target, the choice
        already matches, or no single unambiguous alternative. Silence is the
        safe answer — a wrong correction is worse than no correction.
        """
        if not target or index is None:
            return None
        chosen = self._element(index)
        if chosen is None:
            return None

        ctx = (chosen.get("_context") or "").lower()
        want = target.lower()
        if not ctx:
            return None      # not an ambiguous control; leave it alone
        if want in ctx or ctx in want:
            return None      # already the right one

        matches = [
            el for el in self._last_interactive
            if el.get("role") == chosen.get("role")
            and el.get("name") == chosen.get("name")
            and want in (el.get("_context") or "").lower()
        ]
        if len(matches) != 1:
            return None      # ambiguous or absent — do not guess
        found = matches[0]
        return found["index"] if "index" in found else self._last_interactive.index(found)

    def find_by_signature(self, role: str, name: str):
        """Return the current number whose (role, name) matches, or None. Used
        on cache replay to re-resolve a step against a possibly-changed page."""
        for i, el in enumerate(self._last_interactive):
            if el.get("role", "") == role and el.get("name", "") == name:
                return el["index"] if "index" in el else i
        return None

    # -- acting on a number ---------------------------------------------------

    def _ref_for(self, number):
        """The identity to look for: the registry's, else one made from the
        listed element (a list set by hand has no registry entry)."""
        ref = self.refs.get(number)
        if ref is not None:
            return ref
        el = self._element(number)
        if el is None:
            return None
        from fantoma.dom.refs import Ref
        return Ref(number if isinstance(number, int) else -1, el.get("role", ""),
                   el.get("name", ""), el.get("_frame") or "", el.get("_ordinal", 0),
                   None, el.get("_url") or "", el.get("_context") or "", "")

    def resolve_number(self, page, number):
        """Find the live element for [number]. Returns (handle, status).

        Same role, name and position among look-alikes if their number is
        unchanged; else role and name if exactly one control matches; else
        None with status GONE or AMBIGUOUS. Never guesses.
        """
        ref = self._ref_for(number)
        if ref is None:
            return None, GONE
        try:
            here = page_key(page.url)
        except Exception:
            here = ""
        if ref.page and here and ref.page != here:
            return None, GONE          # a different page: the number means nothing here
        scope = page
        if ref.frame:
            scope = self._frame_for(page, ref.frame)
            if scope is None:
                return None, GONE
        loc, status = resolve_ref(scope, ref, _EMPTY_NAME)
        if loc is None:
            return None, status
        try:
            handle = loc.element_handle() if hasattr(loc, "element_handle") else loc
        except Exception:
            return None, GONE
        return (handle, None) if handle else (None, GONE)

    def can_resolve(self, page, number) -> bool:
        """True if [number] still names exactly one live element."""
        return self.resolve_number(page, number)[1] is None

    def miss_message(self, number) -> str:
        """What to tell the model when [number] could not be used."""
        if self.last_miss and self.last_miss[0] == number and self.last_miss[1] == AMBIGUOUS:
            return ambiguous_message(number)
        if self.last_miss and self.last_miss[0] == number and self.last_miss[1] == SWAPPED:
            return swapped_message(number)
        return gone_message(number)

    def get_element_by_index(self, page, index: int) -> Optional[Any]:
        """Find the element listed as [index] using Playwright role locators.

        This is more stable than CSS selectors — ARIA attributes are
        semantically meaningful and sites are required to maintain them. The
        number resolves by identity (see dom/refs.py), so it still means the
        same element after the page reordered or re-rendered, and it fails
        rather than land on a different one.
        """
        handle, status = self.resolve_number(page, index)
        if handle is not None:
            self.last_miss = None
            return handle
        self.last_miss = (index, status)
        log.info("Element [%s] not usable: %s", index, status)
        return None

    def _frame_for(self, page, frame_name: str):
        for frame in page.frames:
            if frame.name == frame_name or frame.url.split("/")[-1][:20] == frame_name:
                return frame
        return None

    @staticmethod
    def _parse_interactive_from_output(output: str) -> list[dict]:
        """Parse the numbered elements back out of the rendered output.

        The inferred "(in: ...)" label is captured too, so a caller can tell
        which item a repeated control belongs to without re-extracting.
        """
        elements = []
        for line in output.split("\n"):
            match = re.match(r'\*?\[(\d+)\]\s+(\w+)\s+"([^"]*)"', line)
            if match:
                ctx = re.search(r'\(in: (.+?)\)\s*$', line)
                elements.append({
                    "index": int(match.group(1)),
                    "role": match.group(2),
                    "name": match.group(3),
                    "_context": ctx.group(1) if ctx else "",
                })
        return elements
