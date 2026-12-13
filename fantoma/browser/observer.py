"""MutationObserver injection for precise DOM change tracking.

Injects a MutationObserver before each action, collects mutations after.
Reports what changed: added nodes, removed nodes, changed attributes, new text.

Limitations:
- Only fires in the same document (full navigations lose mutations — OK, we detect those via URL).
- Shadow DOM mutations skipped for v0.6.
- Observer disconnected after collection to prevent memory leaks.
"""
import logging
import time
from urllib.parse import urlparse

log = logging.getLogger("fantoma.observer")

_INJECT_JS = """() => {
    if (window.__fantoma_observer) {
        window.__fantoma_observer.disconnect();
    }
    window.__fantoma_mutations = [];

    const observer = new MutationObserver((mutations) => {
        for (const m of mutations) {
            if (m.type === 'childList') {
                for (const node of m.addedNodes) {
                    if (node.nodeType === 1) {
                        const tag = node.tagName.toLowerCase();
                        const cls = node.className && typeof node.className === 'string'
                            ? '.' + node.className.split(/\\s+/)[0] : '';
                        window.__fantoma_mutations.push({type: 'added', value: tag + cls});
                    } else if (node.nodeType === 3 && node.textContent.trim()) {
                        window.__fantoma_mutations.push({type: 'text', value: node.textContent.trim().slice(0, 100)});
                    }
                }
                for (const node of m.removedNodes) {
                    if (node.nodeType === 1) {
                        const tag = node.tagName.toLowerCase();
                        const cls = node.className && typeof node.className === 'string'
                            ? '.' + node.className.split(/\\s+/)[0] : '';
                        window.__fantoma_mutations.push({type: 'removed', value: tag + cls});
                    }
                }
            } else if (m.type === 'attributes') {
                const el = m.target;
                const tag = el.tagName.toLowerCase();
                const id = el.id ? '#' + el.id : '';
                window.__fantoma_mutations.push({
                    type: 'attr',
                    element: tag + id,
                    attr: m.attributeName,
                    value: el.getAttribute(m.attributeName) || ''
                });
            }
        }
    });

    observer.observe(document.body || document.documentElement, {
        childList: true,
        attributes: true,
        subtree: true,
        attributeFilter: ['aria-invalid', 'aria-hidden', 'class', 'disabled', 'hidden', 'style']
    });

    window.__fantoma_observer = observer;
}"""

_COLLECT_JS = """() => {
    if (window.__fantoma_observer) {
        window.__fantoma_observer.disconnect();
        window.__fantoma_observer = null;
    }

    const raw = window.__fantoma_mutations || [];
    window.__fantoma_mutations = [];

    const added = [];
    const removed = [];
    const changed_attrs = [];
    const text_changes = [];

    for (const m of raw) {
        if (m.type === 'added') added.push(m.value);
        else if (m.type === 'removed') removed.push(m.value);
        else if (m.type === 'attr') changed_attrs.push({element: m.element, attr: m.attr, value: m.value});
        else if (m.type === 'text') text_changes.push(m.value);
    }

    return {added, removed, changed_attrs, text_changes};
}"""

_MAX_ADDED = 10
_MAX_REMOVED = 10
_MAX_ATTRS = 5
_MAX_TEXT = 5


def inject_observer(page) -> None:
    """Inject a MutationObserver that records changes. Call BEFORE the action."""
    try:
        page.evaluate(_INJECT_JS)
    except Exception as e:
        log.debug("Failed to inject observer: %s", e)


def collect_mutations(page) -> dict:
    """Collect recorded mutations. Call AFTER the action.

    Returns:
        dict with added, removed, changed_attrs, text_changes lists
    """
    try:
        result = page.evaluate(_COLLECT_JS)
        if not isinstance(result, dict):
            return _empty_result()
        result["added"] = result.get("added", [])[:_MAX_ADDED]
        result["removed"] = result.get("removed", [])[:_MAX_REMOVED]
        result["changed_attrs"] = result.get("changed_attrs", [])[:_MAX_ATTRS]
        result["text_changes"] = result.get("text_changes", [])[:_MAX_TEXT]
        return result
    except Exception as e:
        log.debug("Failed to collect mutations: %s", e)
        return _empty_result()


def format_mutations(mutations: dict) -> str:
    """Format mutations into a compact string for the LLM prompt.
    Returns empty string if nothing interesting happened.
    """
    parts = []
    if mutations["added"]:
        parts.append(f"Added: {', '.join(mutations['added'][:5])}")
    if mutations["removed"]:
        parts.append(f"Removed: {', '.join(mutations['removed'][:5])}")
    if mutations["text_changes"]:
        parts.append(f"New text: {'; '.join(mutations['text_changes'][:3])}")
    if mutations["changed_attrs"]:
        attr_strs = [f"{a['element']}.{a['attr']}={a['value']}" for a in mutations["changed_attrs"][:3]]
        parts.append(f"Changed: {', '.join(attr_strs)}")
    return " | ".join(parts)


def _empty_result() -> dict:
    return {"added": [], "removed": [], "changed_attrs": [], "text_changes": []}


_DOM_STABLE_JS = """(args) => {
    const timeout = args[0];
    const debounce = args[1];
    return new Promise((resolve) => {
        let timer;
        const timeoutId = setTimeout(() => {
            if (observer) observer.disconnect();
            resolve(false);
        }, timeout);

        const observer = new MutationObserver(() => {
            clearTimeout(timer);
            timer = setTimeout(() => {
                observer.disconnect();
                clearTimeout(timeoutId);
                resolve(true);
            }, debounce);
        });

        observer.observe(document.body || document.documentElement, {
            childList: true,
            subtree: true,
            attributes: true,
            characterData: true
        });

        // Start debounce immediately (resolve if no mutations at all)
        timer = setTimeout(() => {
            observer.disconnect();
            clearTimeout(timeoutId);
            resolve(true);
        }, debounce);
    });
}"""


NAV_WAIT_MS = 10000
# Data calls (fetch, XHR) the page has out. One older than CALL_AGE seconds is
# a long poll or a stream and is never waited on; one settle waits on calls for
# CALL_WAIT_MS at most, however many follow each other.
CALL_AGE = 3.0
CALL_WAIT_MS = 3000


class _NavWatch:
    """Which top-level page loads a tab has asked for and not yet got.

    Pressing Enter in a form sends the form and the old page then sits
    perfectly still until the answer arrives. A wait for "the page stopped
    changing" passes at once, and the page was read half way through the
    move: on a login that answers with a redirect, the report showed the
    in-between page (found 2026-12-07 in agent transcripts, where the reply
    after `type --enter` had no title and the form's own address).
    """

    def __init__(self, page):
        self.pending = set()
        self.landing = 0.0          # a load just finished; the new page is about to appear
        # Data calls the page has out: request -> when it was asked for. A
        # button that saves through fetch leaves the page still until the
        # answer comes, so "the page stopped changing" passes too early. The
        # 1-3 s pause after every click used to cover this by accident.
        self.calls = {}
        # When the site last accepted a write (POST, PUT, PATCH, DELETE
        # answered below 400 by the page's own host). A form edited and never
        # saved leaves this behind the edit: the DONE gate reads it.
        self.last_write = 0.0
        page.on("response", lambda r: self._responded(page, r))
        page.on("request", lambda r: self._asked(page, r))
        page.on("requestfinished", self._answered)
        page.on("requestfailed", self._failed)
        page.on("framenavigated", lambda f: self._arrived(page, f))

    def _asked(self, page, request):
        try:
            if request.is_navigation_request() and request.frame == page.main_frame:
                self.pending.add(request)
            elif request.resource_type in ("fetch", "xhr"):
                if len(self.calls) > 200:
                    self.calling()
                self.calls[request] = time.monotonic()
        except Exception:
            pass

    def _responded(self, page, response):
        try:
            request = response.request
            if request.method in ("GET", "HEAD", "OPTIONS") or response.status >= 400:
                return
            if urlparse(request.url).hostname != urlparse(page.url).hostname:
                return              # an analytics beacon is not the site saving
            self.last_write = time.monotonic()
        except Exception:
            pass

    def _answered(self, request):
        self.calls.pop(request, None)
        if request in self.pending:
            self.pending.discard(request)
            self.landing = time.monotonic() + 0.5

    def _failed(self, request):
        self.calls.pop(request, None)
        self.pending.discard(request)

    def calling(self) -> bool:
        """A data call asked for in the last CALL_AGE seconds is still out."""
        cutoff = time.monotonic() - CALL_AGE
        for request, asked in list(self.calls.items()):
            if asked < cutoff:
                del self.calls[request]     # a long poll or a stream: not waited on again
        return bool(self.calls)

    def _arrived(self, page, frame):
        try:
            top = frame == page.main_frame
        except Exception:
            top = True
        if top:
            # The tab is on a new page: whatever was asked for before is over.
            self.pending.clear()
            self.calls.clear()
            self.landing = 0.0

    def busy(self) -> bool:
        return bool(self.pending) or time.monotonic() < self.landing


def watch_navigation(page) -> None:
    """Start noting the page loads `page` asks for (safe to call again)."""
    if page is None or isinstance(getattr(page, "_fantoma_nav", None), _NavWatch):
        return
    try:
        page._fantoma_nav = _NavWatch(page)
    except Exception as e:
        log.debug("navigation watch not installed: %s", e)


def last_write(page) -> float:
    """time.monotonic() of the last write the page's own site accepted, 0.0 if none
    (or if nothing is watching the page)."""
    nav = getattr(page, "_fantoma_nav", None)
    return nav.last_write if isinstance(nav, _NavWatch) else 0.0


def wait_for_navigation(page, timeout: int = NAV_WAIT_MS) -> bool:
    """Wait for a page load that has been asked for and has not arrived.
    True when there was one to wait for (arrived or not)."""
    nav = getattr(page, "_fantoma_nav", None)
    if not isinstance(nav, _NavWatch) or not nav.busy():
        return False
    deadline = time.monotonic() + timeout / 1000.0
    while nav.busy() and time.monotonic() < deadline:
        try:
            page.wait_for_timeout(40)
        except Exception:
            # the document is being replaced: that is the load arriving
            if getattr(page, "is_closed", lambda: False)():
                break
    if nav.busy():
        nav.pending.clear()         # a load that never answers stalls one read, not every later one
        nav.landing = 0.0
    return True


def wait_for_calls(page, timeout: int = CALL_WAIT_MS) -> bool:
    """Wait for the data calls (fetch, XHR) the page has out.
    True when there was one to wait for (answered or not)."""
    nav = getattr(page, "_fantoma_nav", None)
    if timeout <= 0 or not isinstance(nav, _NavWatch) or not nav.calling():
        return False
    deadline = time.monotonic() + timeout / 1000.0
    while nav.calling() and time.monotonic() < deadline:
        try:
            page.wait_for_timeout(40)
        except Exception:
            if getattr(page, "is_closed", lambda: False)():
                break
    return True


def wait_for_dom_stable(page, timeout: int = 5000, debounce: int = 300) -> bool:
    """Wait until the DOM stops changing for `debounce` ms.

    Uses a MutationObserver that resets a timer on every mutation.
    Resolves True when DOM is stable, False on hard timeout.
    Returns True on exception (assume navigation occurred).

    Args:
        page: Playwright page object
        timeout: Hard timeout in ms for one page to go quiet (default 5000)
        debounce: Quiet period in ms (default 300)

    When the action started a page load, the wait goes on until that page
    has arrived and gone quiet too. When it started a data call (fetch or
    XHR), the wait goes on until the answer is in (CALL_WAIT_MS at most for
    the whole call) and the page has gone quiet again. The whole call is
    capped at `timeout` + NAV_WAIT_MS (15 s by default), however many pages
    follow.

    Returns:
        True if DOM stabilized, False if hard timeout hit
    """
    # A page can be still because it is waiting for the next one: a form was
    # sent, a slow link was followed, a redirect hop page (served by Fantoma's
    # domain policy, see settle_hops) has asked for its target. So after each
    # settle, wait for any page load that is still out and settle again; a few
    # rounds cover a chain of redirects.
    from fantoma.browser.domains import on_hop_page, settle_hops
    stable = True
    deadline = time.monotonic() + (timeout + NAV_WAIT_MS) / 1000.0

    def left() -> int:
        return max(0, int((deadline - time.monotonic()) * 1000))

    call_ms = CALL_WAIT_MS

    for _ in range(4):
        replaced = False
        budget = min(timeout, left())
        if budget < debounce:
            break
        try:
            # A hop page is not a stable page: wait it out (at most 5 s).
            stable = bool(settle_hops(page, min(budget, 5000))
                          and page.evaluate(_DOM_STABLE_JS, [min(timeout, left()), debounce]))
        except Exception as e:
            # The document went away under the wait: a new page is arriving.
            log.debug("DOM stability wait failed: %s — assuming navigation", e)
            stable = replaced = True
            closed = getattr(page, "is_closed", None)
            if callable(closed) and closed() is True:
                break
        if wait_for_navigation(page, min(NAV_WAIT_MS, left())) or on_hop_page(page):
            continue
        began = time.monotonic()
        if wait_for_calls(page, min(call_ms, left())):
            # The answer is in (or its time is up): let the page draw it.
            call_ms -= int((time.monotonic() - began) * 1000)
            continue
        if not replaced:
            break
    return stable
