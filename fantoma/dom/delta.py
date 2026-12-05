"""What an action changed, as a short report instead of the whole page list.

A calling agent that clicks "Add to cart" does not need the other forty
controls sent back. It needs to know that the button became "Remove" and the
cart count went up. This compares the page list before and after an action
and reports the difference, keyed by the element numbers the agent already
holds (numbers are stable across reads, see dom/refs.py).

The whole list is sent when the page is new, when there is nothing to compare
against, or when the difference would be longer than the list itself. A report
over the cap is cut and says so, so the caller knows to re-read.
"""

from __future__ import annotations

import re

from fantoma.dom.refs import page_key

DELTA_CAP = 2000
WORDS_SHOWN = 6          # new lines of plain page text one report carries
WORD_CUT = 200           # longest such line
WORDS_READ = 800         # lines of page text compared per read

# Roles whose words are page text and not a control or a heading (headings
# are already on the list). A status line, a form error and a table cell
# all arrive as one of these.
_WORD_ROLES = frozenset((
    "paragraph", "text", "status", "alert", "log", "note", "listitem", "cell",
    "gridcell", "rowheader", "columnheader", "caption", "blockquote", "term",
    "definition", "strong", "emphasis", "generic", "time", "code", "mark",
    "insertion", "deletion", "tooltip", "alertdialog", "dialog", "figure"))
_WORD_LINE = re.compile(r'^\s*- (\w+)(?: "((?:[^"\\]|\\.)*)")?(?: \[[^\]]*\])*(?::\s*(.*))?$')

_ELEMENT = re.compile(r"^\*?\[(\d+)\] (.+)$")
_REREAD = "Run `snapshot` for the whole list."


def _parse(tree: str) -> tuple[dict[int, str], list[str], str]:
    """(numbered element lines, page-text lines, title) of one page list."""
    elements: dict[int, str] = {}
    text: list[str] = []
    title = ""
    in_text = False
    for line in (tree or "").splitlines():
        if line.startswith("Page: ") and not title:
            title = line[6:]
            continue
        m = _ELEMENT.match(line)
        if m:
            elements[int(m.group(1))] = m.group(2)
            in_text = False
        elif line == "Page text:":
            in_text = True
        elif in_text:
            if not line.strip():
                in_text = False
            else:
                text.append(line)
    return elements, text, title


def page_words(aria: str, limit: int = WORDS_READ) -> list[str]:
    """The plain text of a page, one entry per paragraph, message or cell,
    read from the raw accessibility snapshot.

    The page list shows controls and headings. A click that only changes a
    sentence ("Your username is invalid!", "You entered: A") leaves that list
    as it was, and the caller was told nothing changed. Comparing these lines
    before and after an action is what lets the report carry the new sentence.
    """
    words: list[str] = []
    seen: set[str] = set()
    for line in (aria or "").splitlines():
        m = _WORD_LINE.match(line)
        if not m or m.group(1) not in _WORD_ROLES:
            continue
        text = m.group(3) if m.group(3) else (m.group(2) or "")
        text = text.strip()
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
            text = text[1:-1]
        text = " ".join(text.replace('\\"', '"').split())
        if not text or text in seen:
            continue
        seen.add(text)
        words.append(text)
        if len(words) >= limit:
            break
    return words


def _unmarked(tree: str) -> str:
    """The list without the `*` new-element marks, which mean nothing to a
    caller who is being sent the whole list."""
    return "\n".join(line[1:] if _ELEMENT.match(line) and line.startswith("*") else line
                     for line in (tree or "").splitlines())


def tree_delta(before: str | None, after: str, pre_url: str | None = None,
               url: str | None = None, cap: int = DELTA_CAP,
               words_before: list[str] | None = None,
               words_after: list[str] | None = None) -> dict:
    """Compare two page lists. Returns
    {text, full, truncated, added, removed, changed}.

    `full` is True when `text` is the whole list (new page or no baseline).
    `words_before` / `words_after` are `page_words()` of the two states;
    given both, new sentences on the page are reported too.
    """
    after = after or ""
    new_page = (before is None or not before
                or (pre_url is not None and url is not None
                    and page_key(pre_url) != page_key(url)))
    if new_page:
        return _whole(after, cap, why="New page.")

    old, old_text, old_title = _parse(before)
    new, new_text, new_title = _parse(after)
    if not old and not new and before != after:
        # Neither is a numbered list (a crash notice, the DOM fallback).
        return _whole(after, cap, why="Page changed.")

    added = [n for n in new if n not in old]
    removed = [n for n in old if n not in new]
    changed = [n for n in new if n in old and new[n] != old[n]]
    old_set, new_set = set(old_text), set(new_text)
    text_added = [t for t in new_text if t not in old_set]
    text_removed = [t for t in old_text if t not in new_set]

    lines: list[str] = []
    if pre_url is not None and url is not None and pre_url != url:
        lines.append(f"URL: {url}")
    if old_title != new_title and new_title:
        lines.append(f"Title: {new_title}")
    lines += [f"+ [{n}] {new[n]}" for n in added]
    lines += [f"~ [{n}] {new[n]}" for n in changed]
    lines += [f"- [{n}] {old[n]}" for n in removed]
    lines += [f"+ text: {t}" for t in text_added]
    lines += [f"- text: {t}" for t in text_removed]
    if words_before is not None and words_after is not None:
        known = set(words_before) | {_bare(t) for t in new_text}
        fresh = [w for w in words_after if w not in known]
        lines += [f"+ text: {w if len(w) <= WORD_CUT else w[:WORD_CUT] + '...'}"
                  for w in fresh[:WORDS_SHOWN]]
        if len(fresh) > WORDS_SHOWN:
            lines.append(f"+ text: ... and {len(fresh) - WORDS_SHOWN} more new lines of text.")

    counts = {"added": len(added), "removed": len(removed), "changed": len(changed)}
    if not lines:
        return {"text": "No change on the page.", "full": False, "truncated": False, **counts}

    head = "Changed (+ new, ~ changed, - gone):"
    body = "\n".join([head] + lines)
    if len(body) >= len(after) and len(after) <= cap:
        # Most of the page changed: the list itself is the shorter answer.
        return {**_whole(after, cap, why="Most of the page changed."), **counts}
    if len(body) <= cap:
        return {"text": body, "full": False, "truncated": False, **counts}

    kept, size = [head], len(head)
    tail = f"... {{n}} more changes not shown. {_REREAD}"
    room = cap - len(tail) - 8
    for line in lines:
        if size + 1 + len(line) > room:
            break
        kept.append(line)
        size += 1 + len(line)
    kept.append(tail.format(n=len(lines) - (len(kept) - 1)))
    return {"text": "\n".join(kept), "full": False, "truncated": True, **counts}


def _bare(text_line: str) -> str:
    """A page-text line of the list without its indent and heading mark."""
    return re.sub(r"^\(h\d\) ", "", text_line.strip())


def _whole(tree: str, cap: int, why: str) -> dict:
    tree = _unmarked(tree)
    out = {"full": True, "truncated": False, "added": 0, "removed": 0, "changed": 0}
    if len(tree) <= cap:
        out["text"] = f"{why}\n{tree}" if tree else why
        return out
    note = f"\n... list cut at {cap} characters. {_REREAD}"
    cut = tree[: max(0, cap - len(note) - len(why) - 1)]
    cut = cut[: cut.rfind("\n")] if "\n" in cut else cut
    out["text"] = f"{why}\n{cut}{note}"
    out["truncated"] = True
    return out
