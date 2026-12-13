"""The page watcher notes writes the page's own site accepts."""

from unittest.mock import MagicMock

from fantoma.browser.observer import _NavWatch, last_write


def _watch(url="http://shop.test/admin/review/edit/1"):
    page = MagicMock()
    page.url = url
    handlers = {}
    page.on.side_effect = lambda ev, fn: handlers.__setitem__(ev, fn)
    w = _NavWatch(page)
    page._fantoma_nav = w
    return page, w, handlers["response"]


def _resp(method, url, status):
    r = MagicMock()
    r.request.method, r.request.url, r.status = method, url, status
    return r


def test_post_to_own_site_counts():
    page, w, on = _watch()
    on(_resp("POST", "http://shop.test/admin/review/save/1", 302))
    assert last_write(page) > 0


def test_get_error_and_other_hosts_do_not_count():
    page, w, on = _watch()
    on(_resp("GET", "http://shop.test/x", 200))
    on(_resp("POST", "http://shop.test/save", 500))
    on(_resp("POST", "https://analytics.example/collect", 204))
    assert last_write(page) == 0.0


def test_unwatched_page_reads_zero():
    assert last_write(MagicMock()) == 0.0
