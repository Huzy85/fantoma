# Changelog

## Unreleased

Found by running the agent (`Agent.run`) with a local model on the WebArena-Verified shop, forum and shop admin sites and reading each failed run step by step.

### Fixed
- A link, button or heading with a quote mark in its name was listed cut short at the quote and could not be clicked.
- A link whose address starts with `#` or `?` kept the snapshot's quote marks in its address, so same-page and query links were judged wrongly.
- A control whose label holds ": " and which also has text of its own (`aria-label="Sort by: Hot"` around the word "Hot") was missing from the page list. 0.14.0 fixed the plain case only.
- Icon buttons named only by `title` (a forum's vote arrows) were refused as "gone": the check that a number still points at the same row read them as unnamed twins.
- Row labels no longer pick up the text of a `<style>` block, and rows are found on pages with up to 400 look-alike controls (was 80).
- On a page with more controls than the list holds, the controls kept whatever their rank (paging, fields to type in) were put at the end of the list and a later cut could drop them again. They are now chosen by rank over the whole page and survive every cut.

- **Dropdowns and menus built from plain boxes now answer a click.** Many of them act on the press or the release of the mouse button, not on the click (Select2 picks an option on mouse-up). Fantoma sent the click alone, reported success, and nothing was chosen. Controls that are not real buttons, links or fields now get the full press, release and click.
- On a page with many look-alike controls (25 posts, each with its own "Edit"), the one in the row the task names is now on the list. The list used to be cut before each control was told its row, so that control was dropped with the others.
- A click on a link to a site the run may not open (`allowed_domains`) used to be reported as "nothing on the page changed". The agent is now told where the link leads and that it is refused.
- A start that failed part-way (a bad address, a page that would not load) left the browser running, and the next `start()` in the same program was refused ("Sync API inside the asyncio loop"). The browser is now closed before the error is passed on.
- `select` on a built dropdown that was already open (the agent clicked it, then chose) clicked it shut and found no option. An open dropdown is now left open.
- A model that ended its action line with the outcome mark it sees in the history (`TYPE [62] "text" -> OK`) had the quotes and the mark typed into the field. The mark is dropped before the line is read.
- After a good `TYPE` the agent's history no longer says "nothing on the page changed".
- The agent's final answer now sees the list of actions already carried out. On a "do this" task a weaker model answered "I cannot click buttons" over a post the run had just made.
- `select` aimed at an option of an open built list picks that option, and a path-style name ("f/books") matches the option "books".
- An action line that names its control the way the history does (`CLICK button "Post"`) is understood when exactly one control has that role and name.
- On a step planned as "read this page" the agent saw the page as text only, with no numbered controls. When the page needed one more action first (change a report's period, sort a table, open the next page) the model named a number anyway and a control it had never seen was clicked. Nothing is clicked now: the controls are listed from the next step and the model chooses again.
- A text box that already held a value with no quote marks around it in the snapshot (`- textbox: 321 Maple Avenue`, a saved address) was left off the list, so the empty box beside it looked like an unnamed twin and was refused as ambiguous.
- Boxes with no label of their own now carry a caption: the group's `legend` ("ID" over a from/to pair), the nearest label before them, or their table column heading. They are found again by that caption, so typing into a price or date range filter or a box inside a table row works.
- A menu built as a plain list under a button (a grid's "Actions" menu) now lists its items so they can be clicked.
- A plan longer than five steps lost its tail, which was usually the final "Submit". Plans now keep up to eight steps and always keep the last one.
- DONE written in the same reply as a click or typing is held back once, so the model sees what the action did before the run ends.
- Tasks worded with edit, update, change, rename, create, save, cancel, vote, upvote, downvote, follow, approve or assign now count as tasks that must change the page, so a DONE with nothing changed is refused.
- When one action in a reply could not run because its control had gone, the actions after it still ran: a form was submitted without the field that vanished. They are now held back too, and the agent is told which action was not done.
- A plan that opened with a sentence ("Looking at the page, here is the plan:") had that sentence run as its first step.
- A stuck run no longer falls back to a Google search of the task text when the site is on a local address or the task changes something on the site.

- **Star ratings and switches drawn as pictures are read.** When a group of radio buttons or checkboxes is hidden behind styled labels (five stars, a toggle), the page list carries a "Chosen options:" line such as "Rating: 4 selected, of 5 options". Before, the model saw five identical stars and guessed.
- A DONE right after typing into a form, with no save the site has received since, is held back once with a reminder. Tasks that say not to submit are left alone.
- A DONE on a read task while the page says there are more results and a working next-page control exists is held back once.
- Every page title and page-script read now has a time limit. A page whose main thread was stuck never answered `title()` in the fallback reader and held a run for 7 hours.
- Rate, review, comment, like and thumbs up/down tasks now count as tasks that must change the page.
- A filter box in a table grid is found by any header row above it, not only the last one (Magento's review grid puts its filters in the last row).
- Requests to api.openai.com send `max_completion_tokens`, which newer OpenAI models require.
### Added
- **`hover`.** `Fantoma.hover(n)`, `fantoma hover N`, `fantoma_act` with `action="hover"`, and `HOVER [n]` for the agent open a menu that shows only while the mouse rests on its heading. The page gets the hover events first; when nothing answers them (a menu shown by a CSS `:hover` rule) the real pointer is moved there.
- When the task spells out the name of a link that sits inside a closed menu (a shop's category menu), the agent is shown that link's path and address.

### Changed
- The agent is told to work in the place the task names (a forum, category or account), to act from the page the task names, to avoid whole-group buttons (Reorder, Add all to cart, Select all) when one item is meant, and to say no item matches rather than give the nearest one.
- A planned step is shown the whole task above its own instruction, so names and quoted wording are there to copy.
- The agent is told not to carry out a similar action when the one asked for is not offered, and to say so.
- **The agent keeps notes.** A `NOTE` action stores a finding; notes and the list of actions taken are shown at every later step and passed to the planner phase and the final answer. A run no longer forgets what it read two pages ago.
- **Long pages are read in parts.** The page text used to stop after the first 3,000 characters whatever the model did. It now comes in parts, says which part is shown, and `SCROLL` moves to the next or previous one.
- The agent is shown up to 60 controls in page order and 3,000 characters of page text per step (`agent_max_elements`, `agent_page_text`), and one set of look-alike controls can take at most half of it while other controls are waiting.
- Sorting and filtering controls ("Sort by", "Filter") are always listed, and so is anything the last action brought up (an opened menu, a dialog), up to 12 controls.
- The loop guards are less eager: paging through a list is not a cycle, going back to a list between its items is not a loop while something new is seen or noted, and the run is warned once before it is stopped.
- A task that names its own date ("orders from Feb 2023") is no longer told today's date as if it mattered.
- A read-only task with no outcome check falls back to the model's answer, not to failure.

## 0.14.0 — 2026-12-08

### Security
- The Camoufox site-rule fixes found while building this release shipped early as 0.13.3. See that entry for the detail and the two known limits.
- Local and private-network addresses are refused by default in step sessions (`--allow-local` or `allow_local` to permit them).
- **Camoufox: requests made inside a Web Worker now obey the site rules.** This was the first known limit listed under 0.13.3. Camoufox's driver does not report those requests, so no route handler saw them. Fantoma now loads a small request filter into the browser at launch (a generated add-on, removed again on stop). It applies the allow-list, the block-list and the local-address block to every request the browser makes, whatever started it: page, worker, shared worker, a worker started by a worker, `importScripts`, WebSocket. It decides as the Python side does (checked against 8 policies and 71 addresses) and works behind a proxy. If the filter does not answer within 20 s of launch the browser is closed and the start fails. `FANTOMA_CAMOUFOX_FILTER=0` leaves it out.
- With any site rule on, a page's WebSocket to a local or home-network address is refused in the page, as other requests to those addresses already were. It used to be refused only when `block_private` was set, so a block-list alone let a page open `ws://127.0.0.1`.
- Multicast addresses (224.0.0.0/4, ff00::/8) now count as local, and the copy of the rules that runs inside the browser (the Camoufox filter and the page's WebSocket guard) now covers the protocol, documentation and benchmark ranges Python already refused (192.0.0.0/24, 192.0.2.0/24, 198.18.0.0/15, 198.51.100.0/24, 203.0.113.0/24) and strips every trailing dot from a host name, as Python does. Before, a name written with two trailing dots was matched against the lists by Python and not by the in-browser copy. Such a name should not resolve, so this closes a mismatch found in review, not a known way out.
- Known limit, Chromium only, covered by a test that will fail the day it changes: a WebSocket opened inside a Web Worker is not checked against the site rules. Playwright's routes do not see WebSockets and the guard in the page does not run inside workers. Camoufox, the default browser, checks them.

### Added
- **Step commands for agents that can run a terminal.** `fantoma open URL` starts a browser that stays open between commands and prints a short numbered list of the page's controls. `click`, `type`, `select`, `press`, `scroll`, `goto`, `back`, `tabs`, `tab` act on it and reply with only what changed (`+` new, `~` changed, `-` gone). `snapshot` prints the list again, `read` gives the page as Markdown, `screenshot` saves a picture, `sessions` and `close` manage the open browsers. No second model is involved. Exit codes: 0 done, 1 the action failed, 2 bad usage, 3 no open session, 4 blocked.
- **The same controls as MCP tools:** `fantoma_open`, `fantoma_snapshot`, `fantoma_act`, `fantoma_close`. They share the session with `fantoma_read`, `fantoma_login` and `fantoma_extract`, so a login carries over. `fantoma_read` with no url reads the open page. The MCP session closes itself after 30 idle minutes.
- Look-alike controls carry the row they sit in: six "Add to cart" buttons read as `button "Add to cart" (in: Sauce Labs Bike Light)`. Numbers keep their meaning between reads, and a number whose control was swapped for another is refused instead of clicked.
- Secrets the agent never sees: `--secret NAME` (or the `secret` argument of `fantoma_act`) types a value from `~/.config/fantoma/secrets.env` (mode 600, under a `[https://site.com]` line) or `FANTOMA_SECRET_<NAME>`, on that site only. If the page prints the value back the agent sees `<secret:NAME>`.
- `fantoma skill --install claude|codex|gemini|all|DIR`, with `--project`, copies the skill file to the folder that agent reads. The skill file is rewritten around the step commands.
- `fantoma open --proxy URL`, `--allow SITE`, `--block SITE`, `--profile NAME`, `--headed`, `--browser chromium`, `--cdp-url URL`. `FANTOMA_ALLOWED_DOMAINS` and `FANTOMA_BLOCKED_DOMAINS` apply to step sessions too.
- `BrowserEngine` and `Fantoma` take `block_private`; `BrowserEngine.refuse_private()` turns the local-address block on in a running browser; `BrowserEngine.pause()` waits without holding the page's requests; `list_tabs()` rows carry `current`.
- `tools/live_step_check.py` (8 live journeys through the terminal commands) and `tools/live_mcp_step_check.py` (11 through the MCP tools).

### Changed
- **Clicks and page loads answer sooner.** Fantoma used to sleep 1 to 3 s after every click and 1.5 to 4 s after every page load before the result went back to the caller. Those gaps are now booked instead of slept: the next click, typed text or key press waits only for what is left of the gap, so a caller that takes a second or two to decide (any agent) waits for nothing, and a script that fires actions back to back is still spaced out. The gaps themselves are shorter (0.5 to 1.5 s after a click, 1 to 2.5 s after a page load). Measured on Camoufox with 1.5 s between commands: a click 0.4 s (was 1.6 to 2.9), a page change 1.4 s (was 3.1 to 5.1), the first open 4.6 to 5.1 s (was 7.0 to 8.0). The typing rhythm is unchanged.
- **An action waits for the data it asked for.** A button that saves through `fetch` or XHR leaves the page still until the answer comes back, and the old sleep covered that gap by accident. The settle step now waits for the page's own data calls (3 s at most per action; a call older than 3 s is treated as a long poll or a stream and ignored), then lets the page draw the answer.

### Fixed
- Controls whose name contains ": " were missing from the page list (Playwright quotes those lines in its snapshot and the parser skipped them).
- `open` and `goto` look again, for up to three seconds, when a page comes back with nothing on it. A page that redirects in script was read as empty about one time in eight on Camoufox.
- `import fantoma` no longer loads the browser libraries: `import fantoma.cli` takes 0.02 s, was 0.5 s.
- Tests: three tests started Playwright, could not launch stock Chromium and skipped without stopping it. That left every later real-browser test in the same run skipped (103 of them, the security tests included). They now stop it first, and a full run executes them all.
- `click` on a text field pressed Enter after focusing it, which sent a one-field form (a search box, a login step) before anything was typed. Text fields now get the click and the focus, no key press.
- Status messages were missing from the page list and from `read`: a banner such as "Your username is invalid!" or "Item added" sits in an alert or live region, and only its Close link was listed. The list now has a `Messages:` block and `read` puts the message above the main text. Only visible, short messages are shown (five at most), marked as page text like everything else.
- An action now waits for the page it started. After `type --enter` on a login form, or a click on a slow link, the old page sits still until the server answers, and the reply described that page half way through the move: no title or "Loading ...", and the form's own address. Fantoma now tracks the tab's page loads and waits for one that is still out (10 s at most) before it reads the page. The whole wait after one action is capped at 15 s, however many pages follow.
- `fantoma --version` (and `-V`) prints the installed version.
- The skill file no longer says "never put a password on the command line". Agents read that as a ban and gave up on tasks whose password was in the request. It now says: a stored secret is typed with `--secret NAME`, a password the person gave is typed as given, and the secrets file is the person's to edit.
- `tools/live_api_test.py` sends the server's key (`FANTOMA_API_KEY`, or `--env-file` to read it from a `.env`) and says so when the server answers 401. It used to fail every test against a server that has a key.

### Measured
- Unit tests: 1,772 passed, 1 skipped, 2 expected failures. The expected failures are the two known limits: the Chromium worker WebSocket above, and `Fantoma.evaluate()` on Camoufox running outside the page's own scripts (listed under 0.13.3). The skip is Camoufox's `history.back()`, which does nothing in that browser.
- Step commands from the terminal, 8 journeys run three times on each browser: 24 of 24 on Camoufox, 24 of 24 on Chromium. Median reply to an action 245 characters (the full page list it replaces was 1,333), median action 2.0 s (measured before the speed change above), and a command that only asks the session takes 0.06 to 0.07 s.
- The same through the MCP tools, 11 journeys run three times on each browser: 33 of 33 on Chromium, 32 of 33 on Camoufox. The one miss was the empty-page read fixed above; that journey then passed 14 of 14.
- Read, action and protected-site checks on Camoufox with the site rules live: 10 of 10.
- The LLM-driven benchmark (`tools/fantoma_bench.py`, 20 flows run three times): 57 of 60 flows and 90 of 93 checkpoints on each of two local models, Qwen4-35B-A3B and Gemma 4 26B-A4B on llama.cpp. Qwen4 was run again after the speed change above: the same score, and the median flow took 20.6 s, down from 27.2. The three misses on each model are one flow, the key-press page, and they follow from the click fix above. Pressing Enter inside that page's box shows "You entered: ENTER" and reloads the page in the same moment, so the message is gone before the page is graded. The build before the fix scored 60 of 60 because its click sent an Enter of its own: the page reloaded first, and the flow's Enter then landed outside the box, where the message stays. Checked by hand on the final build.
- A Claude Haiku agent given a terminal and the skill file: 10 journeys and 3 reads of sites that refuse a plain fetch (Indeed, Zillow, eBay), each run three times, 39 runs in all. The same agent, tasks and grader were then run with agent-browser 0.45.0 in the terminal.
  - Journeys passed, of 30: Fantoma 28, agent-browser 28. Both lost theirs on the key-press journey: 1 of 3 each (the reload described above).
  - Protected-site reads passed, of 9: Fantoma 6 (Indeed 3 of 3, Zillow 3 of 3, eBay 0 of 3), agent-browser 1 (Indeed 1 of 3). eBay answered both tools with an empty page or an error page that day.
  - Median commands per task: Fantoma 5, agent-browser 7. Tokens into the agent over the 39 runs: 1.73 million with Fantoma, 4.53 million with agent-browser.
  - Median seconds per task: Fantoma 18.0, agent-browser 11.9. Fantoma's figures are from a run after the speed change, on a quiet machine. agent-browser's are from a run made while the local-model benchmark was also running, so its 11.9 is on the slow side and the real gap is wider. Before the speed change Fantoma took 21.1 s and passed 24 journeys and 5 reads under the same load.
- MCP tool descriptions: 3,097 characters for the four new tools, 12,115 for all nine.

## 0.13.3 — 2026-12-06

Security release for Camoufox, the default browser. Upgrade if you rely on `allowed_domains`, `blocked_domains` or the local-address block. Chromium was not affected.

### Security
- **Camoufox: site rules were not enforced on page traffic in 0.12.0 to 0.13.2.** The Firefox setting `dom.serviceWorkers.enabled=false`, added in 0.12.0 to stop service workers, also switches off Playwright's request interception on Firefox. No route handler ran, so the allow list, the block list, the local-address block, the strict redirect checks and the resource blocker saw only the address Fantoma itself was asked to open. A page's own requests, its redirects and its sub-resources were not checked. The setting is gone and request filtering runs on Camoufox again.
- **Camoufox: the service worker lock and the WebSocket guard never reached page scripts.** Camoufox runs init scripts in a separate world from the page, so both guards patched objects the page does not use. They are now installed in the page's own world as well (`main_world_eval`). A page script that tries to register a service worker, or to open a WebSocket to a refused host, gets a `SecurityError` on both browsers.
- New real-browser tests (`tests/test_policy_real_browser.py`) run the hostile code as an inline script in a served page and count the requests that reach the refused host. The older tests used `page.evaluate`, which on Camoufox runs outside the page's world, so they passed while the guards were off.
- Known limits, both covered by tests that will fail the day they change: Camoufox does not report requests made inside a Web Worker to Playwright, so the site rules cannot stop them there (Chromium does); and `Fantoma.evaluate()` on Camoufox runs outside the page's world, where the service worker lock can be stepped round. `evaluate()` runs the caller's own script: no MCP tool exposes it, and the Docker server's `/evaluate` endpoint is off unless `FANTOMA_ALLOW_EVAL=1` is set. If the site rules are your safety boundary on untrusted pages, use `browser="chromium"`.

### Fixed
- Fantoma's pauses after a navigation or an action held back every request the page made, because the site rules answer requests only while a browser call is running. A page that redirects in script (a 404 page that sends you on) could be read half way, or fail with "Execution context was destroyed". Pauses now wait through the browser (`BrowserEngine.pause`).

## 0.13.2 — 2026-12-04

### Added
- Claude Code plugin files (`.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.mcp.json`). The version-drift test now covers them.
- MCP tools carry annotations (read-only and destructive hints), a description on every argument, and server instructions that say page text is untrusted.
- Opt-in done checker (`FANTOMA_DONE_CHECK=1`): when the navigator says DONE on a task that changes something, one separate call sees only the task, the actions and the final page. Fails open. Measured with the same model as judge on the 20-flow benchmark with the fast path off: 41/60 without it, 39/60 with it, so it is off by default.
- `SECURITY.md`: how to report a problem.

### Fixed
- `headless="virtual"` failed on a fresh install with "No module named 'browserforge'". Camoufox 0.5.9 no longer installs browserforge; the screen bound now comes from `camoufox.fingerprints`. The Docker image uses virtual display by default, so every session start in a 0.13.1 container failed.
- Docker image: the fingerprint model Camoufox 0.5.9 installs during `camoufox fetch` goes into fpgen's package folder, which the unprivileged user could not write. The build hands that one folder to the `fantoma` user and fails if the model is not in place afterwards.
- CI: `camoufox fetch` now gets the workflow's GitHub token. The weekly runs had been failing with a 403 from the anonymous API quota.
- `test_post_303_clean_lands_with_a_get` waits for the landing URL, not a fixed 1.5 s. It had failed once on a slow runner.

### Docs
- README: the step cost is now a measured figure. Over 1,530 model steps of the flow benchmark a step sent a median of 2,961 characters (mean 3,180, 90th percentile 3,673), roughly 850 tokens, of which the fixed instructions are 487 on a Qwen tokeniser. The old "about 500 tokens" came from one page.
- Working notes (`PROGRESS.md`, two planning files in `docs/`) and a backup file are no longer in the repository.

## 0.13.1 — 2026-11-06

### Changed
- Camoufox pin moved from 0.5.4 to 0.5.9 (Firefox 158.0.1). It carries the upstream fix for the Playwright driver dying on a page whose JavaScript error has no location (daijro/camoufox#625, June 2026). Playwright must be below 1.63 for this build; Camoufox declares that itself.
- The release workflow now publishes to the MCP Registry after PyPI on every tag (waits for PyPI to serve the version, sets `server.json` from the tag, `mcp-publisher login github-oidc`). The registry entry had sat at 0.11.3 while PyPI was on 0.13.0.

### Docs
- README: the driver-crash note no longer points at the dormant cloverlabs fork; the March 2026 sannysoft/nowsecure figure says which build it was measured on (0.4.11, Firefox 135) and that it has not been re-measured; the Fedora 43 glibc section is marked probably historical, since 0.5.9 loaded a page on Fedora 43 with no shim; the WebVoyager 0.8 pilot is marked historical; a one-line skill install for coding agents.

## 0.13.0 — 2026-11-06

### Security
- Docker image runs as the unprivileged user `fantoma` (uid 1000). `docker-entrypoint.sh` starts as root only to re-own the profiles volume and `/var/log/supervisor`, then drops to that user with `setpriv`; supervisord, Xvfb, x11vnc, websockify, the server and the browsers all run unprivileged. supervisord's socket and pidfile moved to `/tmp`.
- `.dockerignore` added: `.env`, `.git`, `.worktrees`, `.stage-runs`, logs and caches no longer end up in the image. Before this a `COPY . /app` shipped the build directory's `.env` inside the image.

### Fixed
- Clicks on controls that cannot take focus (an `<a role=button>` with no `href`, a disabled control) now use a synthetic click instead of focus + Enter. Before, Enter went to whatever had focus and the action was reported as done; every saucedemo checkout flow failed at "open the cart" on every model.
- DONE is no longer refused for work the fast path already carried out: the premature-DONE guard reads only the instruction that is left, not the "(Already done ...)" note appended to it.
- "sort by price from low to high using the sort dropdown" is handled without the model; the words after "using"/"via"/"with the" name the control, not the option.
- The confirm-dialog record carries `answer` (`accepted`/`dismissed`), so the agent can see what the browser did with it.
- When the fast path has done every step and only a question is left ("Tell me the total"), the answer is read from the page at once instead of handing the model a turn. Models given that turn clicked once more (Finish, Add, the cart link) and left the page the checkpoint wanted.
- The premature-DONE guard ignores sentences that ask for information, so "Tell me how many Delete buttons there are" no longer counts as a pending Delete action. One model wandered for 21 steps, via Google, after its correct answer was refused.
- "Register a new account with username 'x' and password 'y'" is carried out by the fast path: username, password and confirm boxes filled, the form sent, and on refusal the site's own message returned instead of a retry into the same boxes.
- An unlabelled control whose snapshot label ran into the next block ("checkbox 2 Powered by") was reported gone when clicked. Element refs now also match on the text sitting beside the control.
- A success banner marked up as an alert ("You logged into a secure area!" in an `alert-success` box with `role=alert`) was read as a form error and the fast-path login reported failure. Error detection skips success/info/notice styled boxes, and the login helper ignores page notices once the password box has gone.

### Changed
- Profiles volume path is `/home/fantoma/.local/share/fantoma` (was `/root/...`). Update the mount in your compose file; the entrypoint re-owns an existing volume on first start.
- Fast path now carries multi-clause journeys on its own: "add X and Y to the cart, open the cart, click Checkout, enter first name ..., click Continue" runs without a model call, and the model gets only what is left. New handlers: multi-item add, remove, sort, fill several fields, press a key, click N times, wait for the page to settle, accept or dismiss a dialog.
- Task parsing judges the last action in the sentence, so "add it, then remove it" is verified as a removal.
- DeepSeek endpoints get `thinking: {"type": "disabled"}` in the request body. `FANTOMA_LLM_EXTRA_BODY` (JSON) merges extra fields into every chat request for any provider.
- `FANTOMA_LOG_RAW=1` logs each raw model reply (masked, 600 chars) at INFO; the cycle detector keys on the element signature, so clicks on different controls are no longer a "cycle".
- Dialog policy follows the task: a task that says "accept the dialog" accepts it, one that says "dismiss" dismisses, otherwise `FANTOMA_DIALOGS` (default dismiss) applies.
- `tools/fantoma_bench.py` drops any saved session for a flow's site before running it, so a login flow logs in rather than restoring last run's cookies.

## 0.12.0 — 2026-11-05

### Upgrading from 0.11

The defaults are stricter. Read this before you deploy.

- **The HTTP server needs a key or loopback.** With `FANTOMA_API_KEY` unset the server only binds to `127.0.0.1`, refuses any client that is not loopback (503), refuses any browser `Origin` or non-loopback `Host` header (403), and refuses requests that arrive through a proxy (`X-Forwarded-For`, `Forwarded`, `X-Real-IP`, `Via`). The Docker image listens on all interfaces, so the container exits at start unless `FANTOMA_API_KEY` is set (or `FANTOMA_INSECURE_NO_AUTH=1`, on purpose). Send the key as `X-API-Key` or `Authorization: Bearer`. `/health` is always open.
- **noVNC in the container needs `FANTOMA_VNC_PASSWORD`**, or `FANTOMA_VNC_ALLOW_NO_PASSWORD=1`; otherwise the VNC server does not start.
- **Every `POST`, `PUT`, `PATCH` and `DELETE` must send `Content-Type: application/json`** (a JSON body, `{}` for `/stop`). A bare `curl -d` or `requests.post(url)` with no `json=` now gets `415`.
- **Private and internal targets are refused** by the server (and by `DomainPolicy(block_private=True)`): RFC 1918, CGNAT, loopback, link-local, cloud metadata, and `.lan`, `.home`, `.home.arpa` names, after DNS resolution. Set `FANTOMA_ALLOW_PRIVATE=1` to drive an intranet.
- **Request proxies** must be `http`, `https`, `socks5` or `socks5h` on a public host; a proxy on a private address is refused unless `FANTOMA_ALLOW_PRIVATE=1`.
- **MCP over HTTP off loopback needs `FANTOMA_MCP_TOKEN`** (or `FANTOMA_MCP_INSECURE=1`).
- **Strict domain mode (the default under a policy):** cross-origin subresource redirects fail, including http to https and CDN hops (use the final URL); `POST` navigations answered with 307/308 are refused; URLs with a backslash or control character are refused; an SSO login that redirects to another host will not have the password typed; service workers are off; a page that reassigns `window.WebSocket` breaks. Code driving `page.goto` itself must call `fantoma.browser.domains.settle_hops(page)` afterwards.
- `history.json` and `fantoma.log` are written `0600`. Benchmark Telegram settings moved to `FANTOMA_BENCH_TELEGRAM_TOKEN` and `FANTOMA_BENCH_TELEGRAM_CHAT`.
- Known limits are listed in the README (Limitations): the Chromium service worker lock is JS-level hardening; Camoufox strict mode may leave a redirect inside an iframe on the hop page; a sandboxed iframe without `allow-scripts` is not guarded; the Docker image still runs as root.

### Added

- **Prompt order for cache reuse.** The navigator system prompt is now fixed text (rules and action list), byte-identical on every step and every subtask; it no longer carries the subtask or done condition. The user message runs: subtask, done condition and date, then per-step notes (nudge, usable secrets, change line), then the WebMCP tool block when there is one, then the page last. Same content as before, reordered, so a server that caches prompt prefixes (llama.cpp, vLLM, hosted APIs) reuses the whole fixed part on each step. Measured on a local llama.cpp server with a 5-step login-and-add-to-cart task: cached prompt tokens on navigator steps rose from about 510 to about 960 per request. The replan prompt keeps the decompose system text fixed and moves the failure notes into the user message. Design after browser-use's prompt layout (MIT, `browser_use/agent/prompts.py`); independent implementation. Tests: `tests/test_prompt_order.py`.
- **Today's date in prompts.** The navigator, planner (decompose, replan, summarise), extract and validator prompts now say `Today is <weekday> <YYYY-MM-DD>.` right after the task text, so "next Friday" resolves to a real date. It sits in the user message, not the fixed prefix, so the prefix stays identical across days too.
- `FANTOMA_LLM_SLOT_HINT=<n>` (off by default, self-hosted endpoints only) sends `id_slot` so a llama.cpp server keeps a run's prompt cache in one slot. Accepted and honoured through a proxy in testing, but the server's own slot choice already found the prefix, so it gave no measurable gain; leave it unset unless your server picks slots badly.

- **Stable element numbers.** `[12]` now follows the element it was given to instead of its position in a list rebuilt on every read. Each listed element stores role, accessible name, its index among elements with the same role and name, how many such elements there were, and its link target or item label when known (new module `fantoma/dom/refs.py`). A control still on the page keeps its number across reads in a task, a new control gets a new number, and a gone control's number is never reused. The prompt format and the small numbers are unchanged.
- Acting on `[N]` resolves by identity against the live page: the original (same role, name, position) if the number of look-alikes is unchanged; else role and name if exactly one control matches; else the action fails with `element [N] is gone, re-read the page` (or `now matches several identical elements, re-read the page`) in the result notes. It never guesses. A number from another page (different origin or path) is refused. Design after agent-browser's element resolution (Apache-2.0, `cli/src/native/element.rs`: stored id first, role and name fallback, refuse when ambiguous); independent Python implementation, no code copied. Chromium's `aria_snapshot(mode="ai")` refs reset on every read, so they are not used.
- Queued actions are no longer dropped wholesale when the page structure changes. Each one is kept if its target still resolves to exactly one element and dropped if not; the log says which (`keeping N ... dropping M: click[7] (gone or ambiguous)`). If the URL itself changed, everything queued for the old page is still dropped. Actions with no element target are kept. Tests: `tests/test_stable_refs.py`; live check `tools/stable_refs_live.py`.

- **One page read per step.** The navigator arms a step snapshot (`fantoma/dom/page_reads.py`, `AccessibilityExtractor.begin_step()`) so the before/after diff, the element list, the content summary and the state tracker share one ARIA read. It is dropped by `invalidate()` before and after every action, and silently when the page URL changes. Outside a navigator step nothing is cached. Per step: 3 to 5 ARIA reads down to 2 (one at the start, one after the action). The per-element occlusion check is now one `page.evaluate` for the whole element list (about 20 evaluates down to 1).
- Every read in the step loop (ARIA snapshot, scroll info, JSON-LD, occlusion, blocker check) is bounded: default 15 s, `FANTOMA_READ_TIMEOUT` to change. A read that does not answer returns the usual degraded result with a warning in the log, and the rest of that step's reads skip straight to degraded instead of waiting again. The timer needs the main thread; in other threads only Playwright's own `aria_snapshot` timeout applies.
- Each navigator step logs `step N: reads=X evals=Y secs=Z prompt_chars=W`. `tools/read_cost_bench.py` measures the read path per step without a model.
- Optional blocking of fonts and media: `Fantoma(block_resources=True)` / `FANTOMA_BLOCK_RESOURCES=1`, off by default. Blocks only resource types `font` and `media` and URLs ending .woff .woff2 .ttf .otf .mp4 .webm .mp3 .m4a .ogg; never images, stylesheets, scripts or xhr/fetch. Runs before the domain policy and hands everything it does not block on, so the policy still applies. Skipped with one warning when attached to your own Chrome. The count is `engine.blocked_requests` and is logged at stop. Patterns borrowed from Crawlee for Python's `BlockRequestsFunction` (Apache-2.0). New module `fantoma/browser/blocking.py`.
- **Secrets tied to their site.** `sensitive_data` now also takes `{"https://*.example.com": {"password": "..."}}`. A scoped value is typed only if the page URL, read again right before the fill, matches the pattern; otherwise the action fails with "secret 'name' is not allowed on this site" and nothing is typed. The flat format is unchanged. Invalid patterns raise `ValueError` when the `Agent` is built. The matcher is in `fantoma/secrets_scope.py` (design after browser-use's `match_url_with_domain_pattern`, MIT).
- Placeholders scoped to other sites are not listed to the model, and their real values are masked out of page text, planner summaries, extracted answers and the returned result.
- Fast-path `login()` re-checks the page URL before each fill (username and password separately). `POST /run` answers a bad `sensitive_data` pattern with a clean 400 and no secret values in the text.
- `tools/secrets_scope_live.py`: local two-site check, no model.
- Attach to a Chrome you already run: `Fantoma(cdp_url=...)`, `Agent(cdp_url=...)`, `cdp_url="auto"` (reads `DevToolsActivePort`, falls back to port 9222), CLI `--cdp-url` on `read` and `run`, env `FANTOMA_CDP_URL`. Chromium only (Camoufox raises `ValueError`). Fantoma works in its own tab, hides your tabs from the model, and on stop closes only the tabs it opened without closing the browser. Loopback hosts only unless `allow_remote_cdp=True`. Live check: `tools/cdp_attach_live.py`.
- `BrowserEngine.supports_aria_refs()` and `supports_webmcp()` report whether the live page object offers `aria_snapshot(mode="ai")` with `get_by_ref`, and a `webmcp` API. True on Chromium with Patchright 1.64.3, false on Camoufox. `supports_webmcp()` checks the client API only; WebMCP is not enabled yet.
- Chromium option `chromium_full_headless` (env `FANTOMA_CHROMIUM_FULL_HEADLESS=1`), off by default. Headless runs use the full Chrome build instead of chrome-headless-shell, which lacks features such as WebMCP.
- **Agent Skills file.** `skills/fantoma/SKILL.md` tells a coding agent when and how to use Fantoma. It ships inside the package; `fantoma skill` prints it and `fantoma skill --install DIR` copies it to `DIR/fantoma/SKILL.md` (`--force` to overwrite).

- WebMCP support, off by default: `Fantoma(webmcp=True)` / `FANTOMA_WEBMCP=1` (Chromium only; ignored with a warning on Camoufox). Launches full Chrome with `--enable-features=WebMCP`, lists a page's registered tools in the step prompt, and adds a `WEBMCP name {json}` action. `Fantoma.webmcp_tools()` and `Fantoma.webmcp_call(name, args)` expose it directly. Tool text is treated as untrusted (name check, sanitising, caps, injection scan, fencing) and calls with `<secret:...>` placeholders in the arguments are refused. Tools the page marks consequential or not read-only are hidden and refused unless `webmcp="all"` / `FANTOMA_WEBMCP=all`; `untrustedContent` results get a warning. New module `fantoma/webmcp.py`, live check `tools/webmcp_live.py`.

### Security

- **Names are resolved under `block_private`.** `127.0.0.1.nip.io`, `localtest.me` and rebinding names looked public to the textual check and reached the local network and cloud metadata. With `block_private` on (the HTTP server's default), `DomainPolicy.permits()`, `/start`, `/navigate`, `/read`, `/run` and `/login` now resolve the name (3 s timeout, cached 60 s per policy) and refuse it if any address is private, CGNAT included, or if the lookup fails. Policies without `block_private` never resolve. Limit: the browser does its own lookup afterwards, so a rebinding answer that changes between the two lookups can still get through; closing that needs a proxy that pins our resolution and is out of scope.
- **Every redirect hop is checked, and the browser never follows a 3xx itself.** In strict mode only the first `Location` was checked; Chromium and Camoufox followed later hops without running the handler. The first fix verified the chain with `route.fetch` and then handed the browser a 302 to the verified end, but the browser's own request to that URL is never routed, so a server that answered the checker 200 and the browser 302 to a refused host got through (confirmed in a real browser for GET and for POST 303 and 307). Now a page or frame navigation answered with a permitted redirect gets a small `200` page (`no-store`, `default-src 'none'` CSP, nonce-only inline script, `data-fantoma-hop`) that runs `location.replace` to the Location. That is a new navigation, so it comes back through the route handler and is checked again, hop by hop, and the address ends up right. Subresources (images, scripts, fetch, XHR) are walked by the handler with redirects off, every hop checked, and the final response is returned in place of the first, but only while every hop stays on the first URL's origin (see the fifth-audit lines below: a cross-origin hop is refused); the browser is never handed a 3xx. Up to 10 redirects are allowed; the 11th aborts. A `Location` that is not http or https is refused. Cookies and credentials are not forwarded to followed hops. The probe-ahead (HEAD) logic is gone. Chains behind a POST: see the third-audit lines below.
- **Callers of `page.goto` under a policy.** `goto` now resolves on the hop page for a redirecting URL. Fantoma's own navigation (`engine.navigate`, new tabs, `wait_for_dom_stable`) waits for the end of the chain through `fantoma.browser.domains.settle_hops(page)`; code that drives the page directly should call it after `goto`. The real final status is kept in `DomainPolicy.nav_status`.
- **Cross-origin subresource redirects are refused in strict mode.** The handler walked a redirect chain and returned the last answer in place of the first, so a page on one origin could read, with the context's cookies, a body from another origin through a redirect (CORS bypassed), and the far side's `Set-Cookie` landed on the first host. If any hop of a subresource chain differs from the original request in scheme, host or port, the request is aborted with a log line. Same-origin chains still work, and `Set-Cookie` is stripped from what is handed back (the cookie jar has already applied it). Navigations are unchanged: they cross origins through hop pages. A subresource that redirects http to https (or to another host) now fails under a strict policy; use the final URL.
- **One URL check for every fetch.** Python and a browser read `http://127.0.0.2:80\@localhost:80/` differently (host `localhost` to `urlparse`, `127.0.0.2` to a browser, which reads a backslash as a slash), so an allowed-looking Location could reach a refused host. `fantoma.browser.domains.parse_url` now refuses, for http, https, ws, wss and ftp, any URL with a tab, CR or LF, a backslash or whitespace or control character in the authority, or a host or port that changes when backslashes are read as slashes. `DomainPolicy.permits` (and so the HTTP server's URL check) and every redirect `Location` go through it; a Location holding a backslash or control character is refused outright.
- **Service workers are blocked** (`service_workers="block"`) on every context Fantoma creates, Camoufox and Chromium, persistent or not. A worker's `fetch` was not routed, so it could reach a refused host. Checked in both browsers: without the option a worker fetched a loopback address, with it `register` does nothing. A context Fantoma attaches to over `cdp_url` is the user's own and keeps its settings, so service workers there are not blocked by Fantoma; only the tabs it opens are policed.
- **Service worker block closed for real.** `service_workers="block"` only shadows `navigator.serviceWorker.register`; `ServiceWorkerContainer.prototype.register.call(navigator.serviceWorker, '/sw.js')`, deleting the instance property, or doing the same from an iframe's realm registered a worker whose fetches were not routed, and it reached a refused host in both browsers. Camoufox now launches with `dom.serviceWorkers.enabled=false` (merged into the existing prefs, persistent or not). Every context Fantoma creates, both browsers, also gets an init script that locks `ServiceWorkerContainer.prototype.register` and the instance property (non-writable, non-configurable, rejects with `SecurityError`). The Chromium lock is JS-level hardening, not an engine switch. A context attached over `cdp_url` is not covered. Real-browser tests: `tests/test_audit_fixh.py`.
- A page that fakes a hop page with `pushState` stalls `settle_hops` once: the URL is dropped from the policy's hop set when the wait times out.
- Strict mode: if a response comes back in an encoding Playwright cannot decode (anything but gzip, deflate, br, identity), the fetch is retried once with `accept-encoding: identity` and logged; if it is still undecodable the request is aborted with a log line instead of handing the browser compressed bytes.
- Known limits: in Camoufox strict mode a redirect inside an iframe may stay on the hop page; the Chromium service worker lock is JS-level; a sandboxed iframe without `allow-scripts` cannot run the hop script (already listed above).
- **Redirect loops through hop pages stop.** More than 10 consecutive hop pages in one frame (an A to B to A loop ran thousands of requests in Chromium) are refused with a log line. A real answer ends the run.
- **Hop pages send no Referer** (`referrer` meta and `Referrer-Policy: no-referrer`), so the target no longer sees the URL that redirected, and the original `#fragment` is carried across when the Location has none.
- **A page cannot fake a hop page.** Fantoma only waits on a `data-fantoma-hop` page whose URL its own policy served as a hop page and has not served as a real answer since. The wait is capped at 5 s (was 15 s) and `wait_for_dom_stable` returns False, not a truthy value, while a real hop page is still showing.
- `DomainPolicy.nav_status` is keyed by URL without the fragment (use `DomainPolicy.status_for(url)`); it stays per policy, not per tab.
- Known limit: a sandboxed iframe without `allow-scripts` cannot run the hop script, so a redirecting URL loaded in it stays on the hop page.
- The carrier-grade NAT range 100.64.0.0/10 and the names `.lan`, `.home` and `.home.arpa` count as private in the domain policy, from one helper shared with the LLM client (`fantoma/netutil.py`).
- The keyless-remote refusal and `FANTOMA_BLOCK_PRIVATE` now apply under gunicorn and `flask run`, not only `python server.py`: the browser-side block is set when `server.py` is imported, and without `FANTOMA_API_KEY` a client that is not on loopback gets 503 (unless `FANTOMA_INSECURE_NO_AUTH=1`). `/health` stays open.
- `/run` checks a request `proxy`: http, https or socks5 only, and not a private or loopback host unless `FANTOMA_ALLOW_PRIVATE=1`.
- **Redirect chains behind a POST are checked.** Only the first `Location` of a POST was checked and the raw 3xx handed back, so POST 302/303 to a public page to `169.254.169.254` was never looked at. A POST answered 301, 302 or 303 is now followed with GET from the first `Location` on (what the browser does), every hop is checked, and the browser gets one 302 to the verified end. A POST answered 307 or 308 on a page navigation is refused (aborted with a log line), because a follow-up page cannot replay the body. For a subresource the handler replays a 307 or 308 with the original body, and only on the same origin (every cross-origin subresource redirect is now refused, not just POST replays). The HEAD probe from the earlier fix is gone, since it could be answered differently from the real request.
- **The keyless loopback server refuses cross-site requests.** Any web page could POST `text/plain` with `no-cors` to `http://127.0.0.1:7860/run` and the body was parsed as JSON. Bodies must now be `application/json` (415 otherwise; `force=True` is gone everywhere), and with no `FANTOMA_API_KEY` any request that carries an `Origin` header, or a `Sec-Fetch-Site` other than `none` or `same-origin`, gets 403. `/health` is exempt. With a key set the Origin rule does not apply.
- **The keyless guard is no longer blind behind a reverse proxy on the same host.** Without a key, a request carrying `X-Forwarded-For`, `Forwarded`, `X-Real-IP` or `Via` gets 503, because a local proxy makes every remote client look like loopback. A key is mandatory behind any proxy. `FANTOMA_INSECURE_NO_AUTH=1` skips this check only.
- **WebSocket guard honours `block_private`.** It ignored the private-host rule and was only injected when allow or block lists were set. It is now injected whenever `block_private` is on and refuses IP literals (the browser has already normalised `127.1`, `0x7f000001` and decimal forms), IPv6 including mapped and NAT64 forms, `localhost`, the local suffixes and the metadata names. A public-looking name that resolves to a private address cannot be caught in page JavaScript; the request-level check covers HTTP, not WebSockets. The guard is textual only (documented in the module docstring and README).
- A request `proxy` is rebuilt from its parsed parts and handed to the browser as `server` plus `username` and `password`. A netloc with a second `@`, or any comma, semicolon or whitespace, is refused, because the parser and the browser could disagree about the host.
- CLI `history.json` and `fantoma.log` are created owner-only (0600), and tightened if they already exist.
- MCP over HTTP: a non-loopback `FANTOMA_MCP_HOST` is refused unless `FANTOMA_MCP_TOKEN` is set (every request then needs `Authorization: Bearer <token>`) or `FANTOMA_MCP_INSECURE=1`. The HTTP transport also failed to start before (`FastMCP.run` takes no host or port); it now runs through uvicorn.
- Benchmark scripts no longer read a bot token from a personal config file; notifications use `FANTOMA_BENCH_TELEGRAM_TOKEN` and `FANTOMA_BENCH_TELEGRAM_CHAT` and are skipped when unset.
- **Non-network schemes are always refused.** `file:`, `chrome:`, `view-source:`, `resource:`, `javascript:` and `about:` other than `about:blank` are refused by `DomainPolicy.permits()` with or without a policy. `data:`, `blob:` and `about:blank` still pass.
- **The HTTP server refuses private hosts by default.** `/start`, `/navigate`, `/read`, `/run`, `/login` and `/manual/open` reject loopback, private, link-local and cloud metadata URLs, and the browser's own requests and redirects are blocked too (`FANTOMA_BLOCK_PRIVATE`, set by the server). `FANTOMA_ALLOW_PRIVATE=1` lifts it. Direct Python use is unchanged apart from the scheme rule.
- `/run` and `/start` accept a validated `allowed_domains` list.
- **Private-host check covers shorthand forms.** `127.1`, `0x7f000001`, `0177.0.0.1`, IPv4-mapped IPv6, `metadata.google.internal` and `*.internal` are now caught.
- **`/login` cannot type the password on another site.** Credentials are scoped to the login URL's host and the live page URL is checked before each fill, so a redirect mid-login gets nothing. Error text is masked.
- **The server will not start on a non-loopback address without `FANTOMA_API_KEY`** unless `FANTOMA_INSECURE_NO_AUTH=1`. The compose file publishes 7860 and 6080 on 127.0.0.1 only. x11vnc will not start without `FANTOMA_VNC_PASSWORD` unless `FANTOMA_VNC_ALLOW_NO_PASSWORD=1`.
- `/run` rejects `max_steps` outside 1 to 500 and `timeout` outside 1 to 3600 with a 400. A 500 returns a generic message and a log id; the masked error is in the log.
- Dependency floors raised: `mcp>=1.30.0` (fixes five high advisories in 1.26.0) and `werkzeug>=3.1.9`.
- The Dockerfile no longer hides a failed `pip install`.

- **WebSocket guard cannot be bypassed through the prototype.** `Guarded.prototype = Native.prototype` left `WebSocket.prototype.constructor` as the native constructor, so `new (WebSocket.prototype.constructor)(url)` skipped the check. The prototype's `constructor` now points at the guard, and `window.WebSocket` is defined non-writable and non-configurable so a page cannot reassign or delete it to get the native one back. Firefox-based browsers (Camoufox) also hand a script a blank same-origin iframe before the init script has run in it; `iframe.contentWindow` and `contentDocument` are now patched to guard that window on first access. Still open: `window[0]` and `window.frames[0]` reached in that first instant, and WebSockets from workers. Tests in Chromium and Camoufox.
- **GET and HEAD follow-up hops no longer carry the POST body.** Playwright reuses the original request's body (labelled `application/octet-stream`) when `post_data` is left out, so credentials posted to a 302 reached the next URL. Every hop whose method differs from the original now passes `post_data=b""` (confirmed with a local server logging Content-Length and body) and drops content-type, content-length, transfer-encoding and origin.
- **The keyless server refuses a foreign Host header (DNS rebinding).** A page on `attacker.example` whose name later resolves to 127.0.0.1 is same-origin to the browser, so it sent no Origin and no cross-site Sec-Fetch-Site. With no `FANTOMA_API_KEY`, any request whose Host (port removed) is not `localhost`, `127.0.0.1` or `[::1]` now gets 403. `/health` is exempt and not Host-checked. Not applied when a key is set, nor under `FANTOMA_INSECURE_NO_AUTH=1` (an operator who chose an open API on a non-loopback address). The container binds 0.0.0.0 and refuses to start without a key, so it is unaffected.
- **Every POST needs `Content-Type: application/json`, empty or not.** The 415 gate used to skip requests with no body, so a cross-site form POST to `/stop` or `/stop-benchmark` got through. Clients that send an empty POST must add the header (`httpx`'s `json={}` does; Fantoma's own MCP backend and tools already do).
- The DNS lookup pool is 16 workers (was 4), and lookups for the same host that are in flight together share one future, so one slow name asked for many times uses one worker.

### Changed

- Element numbers in `_last_interactive` are stamped as `el["index"]` and are no longer list positions. Code that addressed elements by list position should use `el["index"]` (`tools/live_read_check.py` and the fast path do). `AccessibilityExtractor.reset_refs()` starts a new numbering; the navigator calls it when a task starts.
- The `chromium` extra pins Patchright to `>=1.64.3,<1.65`. Camoufox and Playwright 1.58 are unchanged and import alongside it in one environment.
- Listed for the official MCP Registry: `server.json` and the `mcp-name` line in the README. The headline now says small local models can drive the read path, matching what the measurements show.
- Added `llms.txt`.

### Security

- Element numbers no longer match look-alikes: when the exact role and name finds nothing, the fallback accepts only a name equal after case and whitespace folding, so "Delete" no longer clicks "Undo delete".
- Element numbers for repeated controls (several "Remove" buttons) are checked against their link target and item label before use, so a same-length reorder of rows can no longer land on the wrong row; if nothing matches uniquely the action is refused. A control with neither link target nor label is still found by position only.
- The WebMCP prompt block is masked with the scoped secret store for the current URL; it crashed on `sensitive_data=None` and on the scoped form.
- The field-labelling prompt in form login fences page attribute values as untrusted and cuts each to 40 characters.
- Injection warning excerpts are cut from the same invisible-character-stripped text the match offsets come from.
- The resource blocker aborts a request when handing it on fails, instead of continuing it past the domain policy.
- The action cache directory is created mode 0700 and the setup config file is created 0600 from the first write.
- `fantoma` CLI no longer builds shell strings for `/monitor` and `/clear`.
- Hidden-text removal in `read` also drops text with a sub-pixel font size and absolutely positioned text whose box is fully outside the document.
- The dropdown popup selector built from the page's `aria-controls` is quoted as a CSS string.

### Fixed

- **MCP over HTTP answered 421 to everything off loopback.** `FastMCP("fantoma")` switches DNS-rebinding protection on with a loopback-only Host list at construction, and changing the host later did not widen it. With a non-loopback `FANTOMA_MCP_HOST` the Host list is now rebuilt from the bind address plus `FANTOMA_MCP_ALLOWED_HOSTS` (comma-separated names). Bound to `0.0.0.0` with a token and no names, the Host check is off and the bearer token is the guard.
- The MCP bearer scheme is matched case-insensitively (`bearer` works).
- **Server errors.** Only the new `BadRequestBody` (raised by `_json_object()` and the field accessors) and malformed JSON answer 400. A `KeyError`, `TypeError` or `ValueError` from the library is now a generic 500 with a log id instead of a 400 that echoed key names, and it is logged through `_masked`. HTTP errors such as 404 and 415 come back as JSON.
- `allowed_domains` cleaning no longer resolves names (a hundred entries at 3 s each outlasted the 75 s `/start` watchdog). Literal and suffix private checks stay; `permits()` resolves per request.
- DNS lookups run on a shared pool of 4 threads instead of one new daemon thread per timed-out lookup. When all four are stuck a new lookup is refused and the policy fails closed.
- The redirect limit was off by one: a chain of exactly 10 redirects ending in a 200 was aborted. 10 pass, 11 abort.
- `/login` no longer pretends to check a request proxy; it never used one. The check and its test are gone.

- `fantoma.__version__` and `server.json` said 0.11.3; both now match `pyproject.toml` (0.12.0), and a test keeps them in step.
- The HTTP server answers a missing JSON field or a wrong-shaped body with a 400, and any other unexpected error with the generic JSON 500, on every endpoint (`/press_key`, `/select`, `/scroll` and others returned Flask's HTML 500).

- A timed-out page read no longer makes every later read fail. The "page not answering" flag now expires after 5 seconds and is cleared at the start of each public call (`navigate`, `read`, `extract`, `login`, `Agent.run`), so one timeout cannot poison later calls in the same thread or server process.

- **Fantoma no longer kills other programs' browsers.** Clearing a wedged driver ran `pkill -f playwright/driver/node` (and the same for `camoufox-bin` and the glxtest Xvfb), which matched every Playwright browser on the machine, including a second Fantoma. Only processes started by this Fantoma are touched now. The Docker image sets `FANTOMA_REAP_ALL=1` to keep the old container-wide clean-up, since every browser there is Fantoma's.
- **A page that has arrived is read even when a script stalls.** A script at the end of a page that never finishes loading used to time out the navigation, and the retry in a new tab timed out the same way. When the page already has text on screen, Fantoma now reads it. A page with nothing drawn yet still fails as before.
- The live check reads its table page from scrapethissite.com. the-internet.herokuapp.com now holds scripts in the page head back for 30 seconds, so no browser could draw that page in time.

## 0.11.2 — 2026-10-08

### Security

- **The HTTP server listens on 127.0.0.1 unless a key is set.** With no `FANTOMA_API_KEY` it bound to every interface, so anyone on the network could drive the browser. `FANTOMA_HOST` overrides the choice. The Docker image sets it to `0.0.0.0`, because loopback inside a container cannot be reached from the published port.
- **A proxy named in a request body is ignored without a key.** It routed all browser traffic, logins included, through a host the caller picked. Set `FANTOMA_API_KEY` or `FANTOMA_ALLOW_REQUEST_PROXY=1` to allow it.
- **Profile paths stay under one directory** (`FANTOMA_PROFILE_BASE`, default `~/.local/share/fantoma`). `/start` and `/manual/open` accepted any path.
- **A requested timeout is capped at an hour**, so one call cannot hold the single worker indefinitely.
- **Domain policy covers schemes and private addresses.** With a policy active, `file:`, `chrome:` and `view-source:` are refused, and localhost, private, link-local and cloud metadata addresses are refused unless named in the allow list.
- Saved sessions and the form memory database are written owner-only (0600 files, 0700 folders). A warning is logged when sessions are saved as plain JSON because `cryptography` is missing.
- The weekly monitor runs its sender command without a shell.
- MCP over HTTP logs a warning when bound beyond loopback, since it has no authentication.

### Fixed

- **Dialogs are reported.** A confirm box was cancelled silently while the click reported success. Dialogs are now answered by `FANTOMA_DIALOGS` (`dismiss` by default, or `accept`) and the action result says what the dialog asked.
- **Tabs the site opens are reported**, with a hint to use `switch_tab`.
- **A crashed or closed tab is reported** instead of hanging the next read until the task timeout. Page reads now time out after 20 seconds.
- **HTTP errors are reported.** A 404 or 500 page adds an error to the state.
- **Clickable divs work.** Enter does nothing on a `div` with an `onclick` handler. Non-native elements get the key first and a synthetic click if the page did not react.
- **Pages whose controls sit only in an iframe** (card forms, embedded logins, `srcdoc` consent widgets) listed nothing to click.
- Calling Fantoma from a second thread raises a clear error instead of hanging later calls.

### Performance

- `humanize=False` now reaches the browser. Every click carried a 1 to 3 second pause regardless.
- Fixed sleeps after start, navigate, back and new tab are replaced by a wait for the page to settle.
- Change tracking on pages with thousands of identically named links is linear instead of quadratic.

## 0.11.1 — 2026-10-07

### Fixed

- **A search run in code was reported as not done.** Pressing Enter in a search box submits the form, and the page was read while the new document was still landing, so the read raised "Execution context was destroyed" and the finished search was handed to the model as a failure. A key press now waits for the page the way a click does, and the page title is read again once the new document has loaded.
- **Signup wizards on one URL.** A wizard that shows the password step on the same URL as the email step was reported complete after the first step: the page's "Create your account" heading scored as logged in. A visible password box after a submit now means there is another step to do, the same rule the task verifier applies, and `login()` carries on to it.
- **Terms boxes are ticked in code.** "I agree to the terms" style checkboxes were only ticked when a model labelled the form, so a plain `login()` submitted signup forms with the box empty. Marketing opt-ins ("send me offers") are left alone.
- **Named tabs in a step-by-step session.** `session.tabs`, `new_tab(url, name=)`, `switch_tab("name")` and `close_tab("name")` were lost in the 0.9 rewrite; the CLI's `/tabs` command and the weekly monitor's Multi-Tab check both raised `'_Session' object has no attribute 'tabs'`. Restored, with `session.url` for the current tab's address.
- The weekly live check no longer expects the "Example Domain" heading that example.com dropped in 2026.
- The weekly monitor can hand its report to a sender command (`TELEGRAM_SEND_CMD`, message on stdin) when no bot token is set, so the token can live in one place on the machine.

## 0.11.0 — 2026-09-24

### Added

- **Common steps are done in code, before any model is asked.** Log in, search, pick a dropdown option, type into a field, tick a checkbox, add a named item to the cart and click a named link run without a model when the page leaves no doubt, and the page is checked afterwards. The model gets only what is left and is told what is already done. Measured on GitHub's machines with qwen2.5 7B and 14B: every task in the live check that fits these steps now passes with zero model steps, including searches on DuckDuckGo and Etsy. `fast_path=False` or `FANTOMA_FAST_PATH=0` turns it off.
- **Anti-Captcha and CapMonster**, alongside CapSolver and 2Captcha. `FANTOMA_CAPTCHA_API` / `FANTOMA_CAPTCHA_KEY` configure a service once for the library, the MCP server and the HTTP server.

### Fixed

- A model saying it is done is checked against the page. Before, 7B and 14B models reported success on an untouched dropdown, an empty box and a rejected login. When the page disagrees the model is told why.
- A visible password box after a login attempt now means the login failed (a failed saucedemo login stays on `/`, which was read as success). A select task is judged by what the dropdown holds, not by the option being listed. A click task is no longer failed because the clicked button went away.
- Labelled fields show what was typed; password fields show dots, never their contents.
- 2Captcha was sent CapSolver's task-type names; each service now gets its own. A solver error stops polling instead of waiting out the timeout.

## 0.10.0 — 2026-09-24

### Added

- **Read any page as clean Markdown, no LLM.** `fantoma read URL` on the command line, `Fantoma.read()`, `POST /read` and the `fantoma_read` MCP tool return the page as Markdown (headings, nested lists, tables, code blocks, quotes, links, open shadow DOM, a dropdown's current choice) plus every link on it, absolute and de-duplicated. `main_only` (default on) drops navigation, header, footer, aside and cookie banners; `selector` narrows to one element; `max_chars` cuts on a paragraph boundary.
- **The MCP server runs its own browser.** With `FANTOMA_MCP_BACKENDS` unset, `fantoma-mcp` drives a browser in-process, so an MCP client needs one command and no Docker. `FANTOMA_LLM_URL`, `FANTOMA_LLM_MODEL` and `FANTOMA_LLM_API_KEY` configure the model for `fantoma_run` and `fantoma_extract`; `fantoma_read` and `fantoma_login` need none. In this mode read, extract and login share one session, so a login carries over. Setting `FANTOMA_MCP_BACKENDS` keeps the Docker backends as before.
- **Prompt-injection defences** (`fantoma/safety.py`). Text a person cannot see never reaches a model (`display:none`, `visibility:hidden`, `opacity:0`, `aria-hidden`, `[hidden]`, zero font size, clipped or far off-screen boxes, zero-width and bidi characters). Page text sent to the navigator, planner, answer extraction and `extract()` is fenced in `<untrusted_web_content>` with a random id the page cannot forge, and each system prompt says fenced text is data. `read()` returns `injection_warnings`: excerpts that read like instructions aimed at an AI.
- **Allowed and blocked domains**, enforced by the browser on every request, not only navigation: `Fantoma(allowed_domains=[...], blocked_domains=[...])` or `FANTOMA_ALLOWED_DOMAINS` / `FANTOMA_BLOCKED_DOMAINS`. A page that talks the agent into loading a URL on another host sends nothing.
- **Block-page detection.** `read()` reports `blocked` as `bot_challenge`, `captcha`, `rate_limited`, `access_denied`, `http_error`, `login_wall` or `empty` instead of returning an interstitial as if it were the page.
- **JSON Schema extraction.** `extract()` and `fantoma_extract` accept a real JSON Schema; an object schema returns an object. The older flat `{field: type}` map still returns a list.

### Fixed

- **Found in review before release, and fixed:** the domain policy was bypassed by a redirect from an allowed host and by WebSockets, and ignored Unicode host names; nested web components repeated their text 2^depth times and leaked unslotted text; a failed page walk fell back to raw text that includes hidden text; `selector` pointing at a nav or footer returned nothing, and a bad selector silently returned the whole page; accordion headings built from buttons vanished; SVG icon titles and styles leaked into text; zero-size positioned wrappers hid their visible children; scroll-revealed content was missed (read() now scrolls first); normal short pages were flagged as blocked ("$1,429" read as a 429, "Reference #…" as access denied, the "protected by reCAPTCHA" notice as a captcha, "500 Startups" as an HTTP error); JSON replies with a list inside an object were parsed as the list; a custom dropdown could pick a same-named option from an unrelated native select; an MCP setup relying on the old default backend address silently switched to the built-in browser (it now uses a backend that answers there).
- **`pip install "fantoma[mcp]"` installed an MCP SDK the server could not import.** MCP 2.x renamed `FastMCP`; the extra is now pinned below 2.
- **Native dropdowns never worked for an agent (0/3 on the dropdown flow).** Small models click the `<option>` they want, which does nothing inside a closed native `<select>` in Firefox. Such a click now performs the select. `select()` matches label, then value, then case-insensitively, and opens scripted ARIA dropdowns. A dropdown now shows its current choice, its options are listed directly beneath it, and `[selected]` is no longer lost when an option is also `[disabled]`.
- **A successful select was reported to the model as "No visible changes".** The change line compared only the first state flag and never tracked `[selected]`, and repeated or unnamed controls shared one key, so a change to the second of two checkboxes was invisible too.
- **Controls behind a modal were offered to the model, and the filter meant to hide them never ran.** Its script was called with two arguments where Playwright passes one, so it raised on every element and kept everything. It had also been applied after the list was numbered, which would have shifted every later element one slot. It now runs before numbering, and hides a control only when an overlay (a fixed or sticky layer, or a modal dialog) sits on top of it, so a label drawn over a styled checkbox no longer counts as covering it.
- **Unnamed controls could resolve to a named one.** A bare checkbox was looked up among every checkbox on the page, so with "Agree to terms" and two unlabelled boxes, the second unlabelled box resolved to "Agree to terms". Unnamed controls are now counted among unnamed controls only.
- **Name lookup was a substring match.** `Add` also matched `Add to cart`, so the position among same-named controls was counted over the wrong set. Exact match is tried first.
- **Page furniture outranked the task's controls.** A "Fork me on GitHub" ribbon held slot `[0]` on a checkbox page; a cheap model clicked it and left. Links to other sites and controls in the header, footer or navigation now lose a point unless they match the task, and ranking applies whenever the list is capped, not only when a task is given.
- **Read mode dropped almost all page text.** Unquoted snapshot lines such as `- paragraph: words` matched no pattern, so paragraphs, list items, table rows and footers vanished and content mode returned headings and links only.
- **`treeitem`, `menuitemcheckbox` and `menuitemradio` could never be acted on.** They were in neither the interactive nor the skipped role set.
- **The server flattened JSON Schemas.** `/extract` turned `{"type": "object", "properties": ...}` into `{"type": str, "properties": str}`, so the schema form the MCP tool documented never worked.
- **The Docker image fetched a browser for a different Camoufox release** than the one the package pins, then downgraded the package underneath it. The Dockerfile now pins the same version.
- **A model served from another machine never had thinking turned off.** Only URLs containing `localhost` or `127.0.0.1` were treated as self-hosted, so a Qwen-style thinking model on a LAN address, a Docker service name or a Tailscale address reasoned through its whole token budget on every step. Private, loopback, link-local, CGNAT and `.local`/`.internal` hosts and bare hostnames now count as self-hosted; `FANTOMA_LLM_SELF_HOSTED=1/0` overrides.
- **Four CAPTCHA tests failed on Python below 3.13**, where logging calls `time.time()` and exhausted a three-item mock.

### Also in 0.10.0 (landed on main after 0.9.0)

#### Fixed

- **Unnamed form controls never reached the model.** The element list required a non-empty accessible name, so a bare `- checkbox` in the ARIA snapshot was discarded. On a page whose only task was "tick the first checkbox", the two elements offered were a GitHub ribbon and a footer link: the task was not hard, it was impossible, on every model. Form-control roles (checkbox, radio, textbox, combobox, searchbox, switch, spinbutton, slider) are now listed when unnamed and labelled from the adjacent text node, rendered as `(in: ...)` because per W3C AccName a neighbour does not contribute to an accessible name. Link, button, menuitem, option and tab are deliberately still excluded when unnamed — an unnamed one of those is usually an icon and admitting them floods the list.
- **Unnamed elements with children were dropped entirely.** The snapshot appends `:` to any element that has children, and the no-name pattern anchored to end-of-string, so `- combobox:` matched nothing. Every unlabelled `<select>` on the web was invisible; on the dropdown page the model was shown the three options but never the control to select on.
- **A field disappeared the moment it was filled.** Once a value is present the snapshot writes `- spinbutton: "42"`, which matched neither pattern. The model typed a value and the box it had just used vanished from the next observation, leaving it unable to confirm the value landed or to correct a mistake.
- **Only the first `[...]` group on a line was kept.** `option "Please select an option" [disabled] [selected]` retained `disabled` and silently discarded `selected`. Selection state is the entire feedback signal for "did my choice take effect", so a successful select was indistinguishable from a no-op and agents re-tried choices they had already made. All attribute groups are now collected, and `[selected]` is rendered.
- **Unnamed elements lost their state.** Attributes on a no-name line were returned as a raw string rather than parsed, so `parsed.get("checked")` was always falsey and an unnamed checkbox rendered without `[checked]` — which is the one fact "tick it if it is not already ticked" depends on.

#### Changed

- **`camoufox` is pinned to an exact version.** It was `>=0.4`, so a routine image rebuild moved 0.4.11 to 0.5.4 with nobody choosing it. The one dependency the anti-detection behaviour rests on should not change silently; bump it deliberately and re-run the protected-site checks when you do.
- **README claims now match measurement.** Reading pages works on a small local model — 30/31 real sites for a 35B local MoE, matching the best cheap API model and beating most. Multi-step interaction does not: the same model completed 1 of 6 login and form flows where a frontier model completed all 6. The distinction is now stated up front rather than implied away.
- **Flow test checkpoints verify the live page.** Three of them asserted that the URL still contained the path the flow *started* on, so they were true before the agent acted: a model that errored on every call and issued no actions at all scored 4 of 6. They now read `[checked]`, `[selected]` and the field value off the live ARIA tree via `keep_session`. A `herokuapp-inputs` flow was added.

## 0.9.0 — 2026-07-25

### Added

- **MCP server** (`fantoma/mcp_server.py`). Any MCP client — Claude Code, Claude Desktop, Cursor, or your own agent — can drive a browser directly. Four tools: `fantoma_run`, `fantoma_login`, `fantoma_extract`, `fantoma_health`. Runs over stdio or streamable HTTP. Install with `pip install "fantoma[mcp]"`, or use the `fantoma-mcp` console script.
- **Backend pool with failover.** Browser backends are single-session, so the MCP server hands out one per call and blocks when they are all busy. List several with `FANTOMA_MCP_BACKENDS` to raise concurrency. A call that meets a restarting backend moves to another one immediately instead of waiting; only the final attempt waits, so a single-backend setup still behaves correctly.
- **Structured task parsing** (`fantoma/task_spec.py`). A task sentence is parsed once into action, target and values, so the navigator matches a named target rather than re-interpreting prose every step. Extraction is deterministic — quoted text is the target in nearly every human-written task, and code finds it more reliably than a small model. An LLM is consulted only when there are no quotes, and its answer is rejected unless it appears verbatim in the task.
- **Outcome verification.** The finished page is checked against the parsed target and a failed check flips `success` to `False`, surfaced as `verified` and `verify_reason`. Verification is fail-open: an unparsed task, or a browser that has already closed, reports ok rather than inventing a failure.
- **`keep_session`** on `/run` (`Agent.run(keep_open=True)`) leaves the browser on the final page so callers can inspect what a run actually did, plus `final_url`, `final_title` and `steps_detail` on the result.
- **Inferred labels for repeated controls.** A product grid names every button "Add to cart", so each is rendered with the item it belongs to as `(in: ...)`, marked as inferred because per W3C AccName a neighbour does not contribute to an accessible name. Relevance scoring reads that context too, since a button called "Add to cart" matches none of the task's keywords.
- **Flow and agentic test harnesses** (`tools/live_flow_test.py`, `tools/live_agentic_test.py`) covering multi-step journeys graded on the browser's end state with partial credit per checkpoint.
- **Live site matrix** (`tools/live_site_matrix.py`). 19 real sites across five difficulty tiers, run through the pool. Each case checks the answer contains something only the correct page would say, so a confident wrong answer counts as a failure. First run: 16/19 in 145s, with protected sites 5/5, JS-heavy 3/3 and docs 4/4.

### Fixed

- **Sessions could not be reused after `stop()`.** `stop()` ran Camoufox's `__exit__` on a worker thread, but Playwright's sync API is thread-bound, so the call failed silently: the driver was never shut down, one browser leaked per session, and the next `start()` raised "Sync API inside the asyncio loop". `__exit__` now runs on the calling thread under a watchdog that kills the driver if it blocks, and is skipped entirely when the driver process is already gone.
- **`/run` after `/login` broke the server.** `/login` and `/start` leave a session open by design, and `/run` then built a second browser on the same thread. Two live sync Playwright instances per thread is not possible. `/run` now releases any existing session first.
- **A crashed browser driver poisoned the worker permanently.** The Playwright Firefox driver dies on some pages (a page JS error with no location kills its bundle), leaving the sync API bound to a dead transport with nothing repairable in-process. Unrecoverable states now return 503 with `retryable: true` and exit, so the supervisor supplies a clean worker.
- **Hung requests are now bounded.** Playwright can hang rather than raise, and a hung worker is worse than a crashed one — a process supervisor sees RUNNING and leaves it alone while the container serves timeouts. Every request runs under a watchdog (75s for `/start`, longer for task endpoints, and always above a client-supplied `timeout`).
- **Extraction could return a previous page's content as a confident answer.** `/start` answers 409 when a session already exists; the MCP extract flow ignored the status and read whatever page was loaded, reporting `success: true`. Observed live: a request for bbc.co.uk/news returned "Example Domain". The session is now cleared before every start, and a start that returns no page state fails loudly instead of guessing.
- **The model's choice of element was discarded.** Resolution looked an element up by role and name and then took `.first`, so all six "Add to cart" buttons on a product grid resolved to the first product no matter which index was chosen. Each control now records its position among identically-named siblings, in DOM order before pruning reorders anything, and resolves with `locator.nth()`.
- **Repeated controls were deleted before the model saw them.** Interactive elements were deduplicated by `(role, name)`, keeping only the first, so five of six "Add to cart" buttons vanished and a specific item could not be chosen at all. Repetition noise is handled by relevance scoring and by capping the list, so the deduplication was redundant as well as destructive.
- **Queued actions reused stale element numbers.** Numbers are captured once per step, so any action after a re-render acted on whatever then sat at that number — two clicks on one index added two different products. A batch now stops when the element set changes; value-only changes do not stop it, so filling a form still works.
- **`changed` reported that nothing had happened after any in-page action.** It was a copy of `url_changed`, so clicking "Add to cart" on a single-page shop reported no change while the button had plainly become "Remove". It now compares the accessibility tree against the previous action's.
- **DONE was accepted without evidence.** A task that asks the agent to act is not finished until something was acted on; the agent announced completion on merely reaching the right page. DONE is now refused until a click, keystroke or selection has succeeded, twice at most so a stuck run still ends.
- **Verification passed runs with unwanted side effects.** Checking only that the target was present passed a run that added the right item and a wrong one. It now fails when more changed than was asked for.
- **22 long-standing test failures.** The landmark and DOM-mode suites had been red since June. The cause was a stale fixture, not a broken feature: the mock page never stubbed `page.evaluate`, so once `extract_aria` gained viewport scroll hints every test raised `TypeError` before reaching any landmark logic. Suite is now 659 passing, zero failing.

### Changed

- README rewritten to lead with the architecture — accessibility tree rather than screenshots, and the token economics that make small local models practical — instead of "undetectable". Two claims that would not survive scrutiny were corrected: accessibility law does not grant automated access a legal right, and no automation is undetectable against session-level behavioural scoring.
- Added `What It's For` and `Responsible Use` sections, and a `Reliability` section documenting crash-only recovery, the request watchdog and failover.
- `/health` deliberately does not start a browser. That is documented now, because a green health check means the HTTP server is up, not that the browser works.

### Notes

The element-resolution defect above is worth calling out: it silently discarded several other correct fixes made alongside it, because every improvement to how the page was presented was thrown away one line before the click. When a fix appears to have no effect, check that the fixed code ran at all — an action cache replaying a plan recorded while a bug was live will happily hide it.

Driver crashes are intermittent rather than tied to particular sites. Pages that repeatedly killed a single backend load fine once there is somewhere to fail over to. Running at least two backends is the difference between a crash being a retry and a crash being a failure.

## 0.7.0 — 2026-04-01

Tool/agent separation: `Fantoma` (browser tool, no LLM required) and `Agent` (LLM loop). Docker image with HTTP API and a noVNC manual-intervention hatch.
