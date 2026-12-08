"""Item labels for repeated controls, taken from the row each one sits in.

A product grid has one "Add to cart" per product. `annotate_ambiguous` names
each from the link above it, which fails when the product title is not a link
(saucedemo's titles are buttons) and can borrow from the wrong neighbour.

This looks at the page instead of the list. For a group of controls with the
same role and name, the row of one of them is the largest ancestor that holds
no other member of the group: the product card, the table row, the list item.
The label is a short piece of that row's visible text that no other row in the
group shares.

It is still a hint, not an accessible name, and it is rendered as "(in: ...)"
like the link-derived one. Guards:

* rows must look like rows: at least two of them with the same tag and either
  the same parent or the same first class. A "Search" button in the header and
  another in the page body sit in unrelated containers and get nothing;
* a text shared by two rows ("In stock", "Edit") is never used;
* any failure, or a count that differs from the list, means no row labels
  (a label from the link above, if there was one, stays).

The label is checked again when the number is used (`refs._CONTEXT_JS` looks
for it in the control's row), so a control that moved to another row is
refused instead of clicked.
"""

from __future__ import annotations

import logging

from fantoma.dom.page_reads import safe_evaluate_all

log = logging.getLogger("fantoma.rows")

# Groups looked at per read, and the largest group (a forum thread with 125
# comments has 125 "Reply" links; 80 was too few and left all of them without
# a label). Each group is one call
# into the page, so the biggest groups go first (a column of "Add to cart"
# before a pair of twin links); the rest keep whatever label they had.
MAX_GROUPS = 12
MAX_GROUP_SIZE = 400

# Options belong to their dropdown, which is how they are told apart.
_SKIP_ROLES = {"option"}

# Runs on every control of one group at once (locator.evaluate_all).
ROW_LABELS_JS = r"""(els) => {
  const fold = s => (s || '').replace(/\s+/g, ' ').trim();
  const own = els.map(el => fold(el.getAttribute('aria-label') || el.innerText || el.value || '').toLowerCase());
  const rows = els.map(el => {
    let row = el;
    for (let i = 0; i < 10; i++) {
      const up = row.parentElement;
      if (!up || up === document.documentElement) break;
      if (els.some(o => o !== el && up.contains(o))) break;
      row = up;
    }
    return row === el ? null : row;
  });
  const cls = r => ((r.getAttribute('class') || '').trim().split(/\s+/)[0] || '');
  const alike = (a, b) => a.tagName === b.tagName
    && (a.parentElement === b.parentElement || (cls(a) !== '' && cls(a) === cls(b)));
  const ok = rows.map((r, i) => !!r && rows.some((o, j) => j !== i && o && alike(o, r)));
  // What a person reads in the node. innerText is empty for a link that
  // holds only a picture, and textContent then returned the CSS of a <style>
  // block inside it: a shop's grid labelled every button
  // "(in: .product-image-container-71337 { width: 240px; })", and the click
  // was then refused because that text is not in the row a person sees.
  const text = n => {
    const t = fold(n.innerText);
    if (t) return t;
    const c = n.cloneNode(true);
    for (const x of c.querySelectorAll('style,script,noscript,template')) x.remove();
    return fold(c.textContent);
  };
  const picks = ['h1,h2,h3,h4,h5,h6,[role=heading]', 'th', 'a[href],[role=link]',
                 'dt,legend,summary,figcaption,caption',
                 '[class*="title" i],[class*="name" i]'];
  const cands = rows.map((row, i) => {
    if (!row || !ok[i]) return [];
    const el = els[i], out = [];
    const push = t => {
      t = fold(t);
      if (t.length > 60) t = t.slice(0, 60).trim();
      if (t.length < 2 || !/\p{L}/u.test(t) || t.toLowerCase() === own[i]) return;
      if (!out.includes(t)) out.push(t);
    };
    const al = row.getAttribute('aria-label');
    if (al) push(al);
    for (const sel of picks) {
      let n = null;
      try { n = row.querySelector(sel); } catch (e) { n = null; }
      if (n && n !== el && !n.contains(el) && !el.contains(n)) push(text(n));
    }
    if (row.tagName === 'TR') {
      for (const td of row.cells) { if (!td.contains(el)) { push(text(td)); break; } }
    }
    for (const line of (row.innerText || '').split('\n')) {
      push(line);
      if (out.length >= 8) break;
    }
    return out;
  });
  const seen = new Map();
  for (const list of cands)
    for (const t of new Set(list.map(t => t.toLowerCase()))) seen.set(t, (seen.get(t) || 0) + 1);
  return cands.map(list => list.find(t => seen.get(t.toLowerCase()) === 1) || '');
}"""


def _read_labels(page, role: str, name: str, snapshot=None):
    def read():
        try:
            loc = page.get_by_role(role, name=name, exact=True)
            return safe_evaluate_all(loc, ROW_LABELS_JS, label="row labels")
        except Exception as e:
            log.debug("row labels for %s %r failed: %s", role, name, e)
            return None

    if snapshot is not None:
        return snapshot.memo(("row-labels", role, name), read)
    return read()


def annotate_rows(page, elements: list[dict], snapshot=None, only=None) -> list[dict]:
    """Set `_context` on repeated controls from the row each one sits in.

    `elements` is the main-frame list in page order. A row label replaces
    one borrowed from the link above (`annotate_ambiguous`), which is a guess
    from list order: on books.toscrape.com it gave two books' buttons the
    title of the book before them. A control with no row label keeps what it
    had. `only` is a set of (role, name) pairs: groups not
    in it are left alone (the caller passes the pairs it is about to show).
    Mutates and returns the list.
    """
    groups: dict[tuple, list[dict]] = {}
    for el in elements:
        role, name = el.get("role", ""), el.get("name", "")
        if not name or role in _SKIP_ROLES:
            continue
        groups.setdefault((role, name), []).append(el)

    looked = 0
    for (role, name), group in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(group) < 2 or len(group) > MAX_GROUP_SIZE:
            continue
        if only is not None and (role, name) not in only:
            continue
        # Links that share a name and a target are the same link shown twice.
        if role == "link" and len({el.get("_url") or "" for el in group}) < 2:
            continue
        if looked >= MAX_GROUPS:
            break
        looked += 1
        labels = _read_labels(page, role, name, snapshot)
        # The page must agree with the list on how many there are, or the
        # labels would be handed to the wrong controls.
        if not isinstance(labels, list) or len(labels) != len(group):
            continue
        folded = name.casefold()
        for el, label in zip(group, labels):
            if not isinstance(label, str) or not label:
                continue
            # "View details for Sauce Labs Backpack" (in: Sauce Labs Backpack)
            # tells the reader nothing the name did not.
            if label.casefold() in folded:
                continue
            el["_context"] = label
    return elements
