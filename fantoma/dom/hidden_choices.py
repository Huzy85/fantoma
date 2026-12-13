"""Which option is chosen in a group whose own inputs are hidden.

Star ratings and swatch pickers often hide the real radio buttons
(display:none) and draw a row of identical labels instead: "★ ★ ★ ★ ★".
The accessibility tree drops hidden inputs, so the agent saw five stars on
every review and reported every rating as 5 (WebArena-Verified shop admin
tasks 119, 121, 123, 214, 772, 774, measured 2026-12-12). The colouring that
tells a person "4 stars" lives in CSS, which no text reading carries.

This reads the checked state straight from the inputs, for groups where the
input is hidden but a label is on screen, and states it in words.
"""

from __future__ import annotations

import logging

log = logging.getLogger("fantoma.hidden_choices")

MAX_GROUPS = 8

_JS = r"""(maxGroups) => {
  const hidden = (el) => {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') return true;
    const r = el.getBoundingClientRect();
    return r.width < 2 || r.height < 2;
  };
  const shown = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden';
  };
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const groups = new Map();
  for (const el of document.querySelectorAll('input[type=radio], input[type=checkbox]')) {
    const key = el.name || el.id;
    if (!key) continue;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(el);
  }
  const out = [];
  for (const [name, inputs] of groups) {
    if (out.length >= maxGroups) break;
    if (inputs[0].type === 'radio' && inputs.length < 2) continue;
    // Only groups a person reads through their labels: inputs hidden, a label shown.
    if (!inputs.every(hidden)) continue;
    if (!inputs.some(i => i.labels && Array.from(i.labels).some(shown))) continue;
    const checked = inputs.filter(i => i.checked);
    // The group's caption: a legend, or the label of the field it sits in.
    let caption = '';
    const box = inputs[0].closest('fieldset, [role=radiogroup], .field, .admin__field, tr, li, div');
    if (box) {
      const cap = box.querySelector('legend, .label, label:not([for]), th, [class*=label]');
      if (cap && !inputs.some(i => i.labels && Array.from(i.labels).includes(cap))) caption = clean(cap.textContent);
    }
    const labelOf = (i) => clean(i.labels && i.labels[0] ? i.labels[0].textContent : '');
    const texts = inputs.map(labelOf);
    const sameText = new Set(texts).size < texts.length;
    // Identical labels ("★" x5) say nothing: name the option by its id or value.
    const nameOf = (i) => {
      const t = labelOf(i);
      if (t && !sameText) return '"' + t + '"';
      return (i.id || i.value || '?');
    };
    out.push({
      caption: caption.slice(0, 60), name, type: inputs[0].type, count: inputs.length,
      checked: checked.map(nameOf), values: checked.map(i => i.value), symbols: sameText,
    });
  }
  return out;
}"""


def hidden_choices(page) -> list[str]:
    """One line per group of hidden inputs, saying what is chosen. Never raises."""
    try:
        from fantoma.dom.page_reads import safe_evaluate
        groups = safe_evaluate(page, _JS, MAX_GROUPS, label="hidden choices")
    except Exception as e:
        log.debug("hidden choice read failed: %s", e)
        return []
    if not isinstance(groups, list):
        return []
    lines = []
    for g in groups:
        if not isinstance(g, dict):
            continue
        what = g.get("caption") or g.get("name") or "choice"
        n = g.get("count", 0)
        chosen = g.get("checked") or []
        if g.get("type") == "checkbox" and n == 1:
            # A styled on/off switch: say on or off, nothing more.
            lines.append(f"{what}: {'on' if chosen else 'off'}")
            continue
        note = " (drawn as identical symbols; trust this line, not the symbols)" if g.get("symbols") else ""
        if chosen:
            lines.append(f"{what}: {', '.join(chosen)} selected, of {n} options{note}")
        else:
            lines.append(f"{what}: nothing selected, of {n} options{note}")
    return lines
