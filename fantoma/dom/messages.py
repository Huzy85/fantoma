"""What the page is telling the user right now: "You logged out", "Your
username is invalid", "Added to basket".

Sites put these in a status or alert box, or a region marked aria-live, often
outside the main content block. The snapshot listed the box's Close link and
dropped its words, and `read` looked only inside the main block, so an agent
that had just logged out could not see the page say so (found 2026-12-07 in
agent transcripts).

Only boxes a person can see are read, the same rule the rest of the reading
code follows for hidden text. A live region longer than a short message (a
results list or a chat log marked aria-live) is left to the normal page text.
"""

from __future__ import annotations

import logging

log = logging.getLogger("fantoma.messages")

MAX_MESSAGES = 5
MAX_LENGTH = 400

_JS = r"""([maxCount, maxLength]) => {
  const SEL = '[role=alert],[role=status],[role=log],[role=alertdialog],[aria-live]:not([aria-live="off"]),output';
  const out = [], seen = new Set();
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 3 || r.height < 3) return false;          // the 1px "screen reader only" trick
    if (el.checkVisibility) return el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
  };
  for (const el of document.querySelectorAll(SEL)) {
    if (out.length >= maxCount) break;
    if (el.parentElement && el.parentElement.closest(SEL)) continue;   // its parent is already read
    if (!shown(el)) continue;
    let text = (el.innerText || '').replace(/\s+/g, ' ').trim();
    // The box's own Close control is not part of the message.
    for (const c of el.querySelectorAll('a, button, [role=button]')) {
      const label = (c.getAttribute('aria-label') || c.getAttribute('title') || '').toLowerCase();
      const own = (c.innerText || '').replace(/\s+/g, ' ').trim();
      // A bare mark (×, ✕, x) or a control named Close. A short link that is
      // part of the sentence ("Showing page 2") stays.
      const mark = /^[^\p{L}\p{N}]{1,2}$/u.test(own) || /^x$/i.test(own);
      if (own && text.endsWith(own) && (mark || /close|dismiss/.test(label) || /^(close|dismiss)$/i.test(own)))
        text = text.slice(0, text.length - own.length).trim();
    }
    if (!text || text.length > maxLength || seen.has(text)) continue;
    seen.add(text);
    out.push(text);
  }
  return out;
}"""


def page_messages(page) -> list[str]:
    """Short status and alert texts visible on the page, in page order."""
    try:
        found = page.evaluate(_JS, [MAX_MESSAGES, MAX_LENGTH])
    except Exception as e:
        log.debug("reading page messages failed: %s", e)
        return []
    if not isinstance(found, list):
        return []
    from fantoma.dom.markdown import strip_invisible
    out = []
    for text in found:
        if isinstance(text, str):
            text = " ".join(strip_invisible(text).split())
            if text and text not in out:
                out.append(text)
    return out
