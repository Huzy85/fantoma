"""Stealth patches — fix detectable fingerprint gaps that Camoufox misses.

Camoufox handles the big stuff (canvas, WebGL renderer, UA string). These
patches fix the smaller signals that fingerprinting scripts like X's
LoginJsInstrumentationSubtask check:

Two layers:
- Native: Camoufox config + firefox_user_prefs (hardwareConcurrency, buildID)
- JS init script: performance.now precision, plugins, webdriver reinforcement

Applied via Camoufox launch config and context.add_init_script().
"""

import logging
import os
import weakref

log = logging.getLogger("fantoma.stealth")

# Firefox 135.0 was released 2025-02-04. BuildID format: YYYYMMDDHHMMSS
_FIREFOX_BUILD_ID = "20250204120000"

# Realistic core count for a desktop Linux machine
_HW_CONCURRENCY = 8


def get_camoufox_config():
    """Return Camoufox kwargs for native-level stealth patches.

    These override values at the C++ level inside Firefox — JS can't detect
    or bypass them. Merge into Camoufox() constructor kwargs.
    """
    cfg = {
        "config": {
            "navigator.hardwareConcurrency": _HW_CONCURRENCY,
        },
        "i_know_what_im_doing": True,
        "firefox_user_prefs": {
            "general.buildID.override": _FIREFOX_BUILD_ID,
            # Reduce timer precision to realistic level (100 microseconds)
            # Default Camoufox sets this very high (causes Infinity in some checks)
            "privacy.reduceTimerPrecision": True,
            "privacy.resistFingerprinting.reduceTimerPrecision.microseconds": 100,
            # dom.serviceWorkers.enabled must stay on. Firefox runs Playwright's
            # request interception on the service worker intercept path, so with
            # that pref off no route handler is ever called and the domain policy
            # sees no request at all (0.12.0 to 0.13.2 shipped that way). Service
            # workers are stopped by apply_sw_lock() in the page's own world.
        },
        # Camoufox runs init scripts in an isolated world unless they carry the
        # "mw:" prefix, and the prefix only works with this option on. The
        # service worker lock and the WebSocket guard have to run where the
        # page's scripts run: see add_page_script().
        "main_world_eval": True,
    }
    # Opt-in stealth kill-switches. Off by default — outright blocking can be a
    # tell on some sites, so Camoufox's spoofing is the default. Turn on for a
    # session that must leak neither (e.g. behind a VPN where a WebRTC leak
    # would expose the real IP).
    if os.environ.get("FANTOMA_BLOCK_WEBRTC", "").lower() in ("1", "true", "yes"):
        cfg["block_webrtc"] = True
    if os.environ.get("FANTOMA_DISABLE_WEBGL", "").lower() in ("1", "true", "yes"):
        cfg["firefox_user_prefs"]["webgl.disabled"] = True
    return cfg


def get_stealth_script():
    """Return JS that patches detectable fingerprint gaps.

    Must run before any page scripts (via add_init_script).
    Only patches things that can't be fixed at the native level.
    """
    return """(() => {
    // 1. Fix performance.now() precision
    // Even with reduced timer precision config, ensure the output looks
    // natural — consistent rounding, no Infinity, monotonically increasing.
    const _perfNow = performance.now.bind(performance);
    let _lastTime = 0;
    Object.defineProperty(performance, 'now', {
        value: function() {
            let t = _perfNow();
            // Round to ~0.1ms like real Firefox on Linux
            t = Math.round(t * 10) / 10;
            t += Math.random() * 0.05;
            if (t <= _lastTime) t = _lastTime + 0.1;
            _lastTime = t;
            return t;
        },
        writable: false,
        configurable: true,
        enumerable: true,
    });

    // 2. Reinforce navigator.webdriver = false
    // Some scripts check this via multiple paths or after page load
    try {
        Object.defineProperty(Navigator.prototype, 'webdriver', {
            get: function() { return false; },
            configurable: true,
            enumerable: true,
        });
    } catch(e) {}

    // 3. Fix navigator.plugins (empty array = automation signal)
    try {
        if (navigator.plugins.length === 0) {
            const fakePlugins = {
                length: 5,
                0: { name: 'PDF Viewer', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
                1: { name: 'Chrome PDF Viewer', filename: 'internal-pdf-viewer', description: '' },
                2: { name: 'Chromium PDF Viewer', filename: 'internal-pdf-viewer', description: '' },
                3: { name: 'Microsoft Edge PDF Viewer', filename: 'internal-pdf-viewer', description: '' },
                4: { name: 'WebKit built-in PDF', filename: 'internal-pdf-viewer', description: '' },
                item: function(i) { return this[i] || null; },
                namedItem: function(n) {
                    for (let i = 0; i < this.length; i++) {
                        if (this[i] && this[i].name === n) return this[i];
                    }
                    return null;
                },
                refresh: function() {},
                [Symbol.iterator]: function*() {
                    for (let i = 0; i < this.length; i++) yield this[i];
                },
            };
            Object.defineProperty(Navigator.prototype, 'plugins', {
                get: function() { return fakePlugins; },
                configurable: true,
                enumerable: true,
            });
        }
    } catch(e) {}
})();"""


# Contexts whose init scripts land in an isolated world unless prefixed
# (Camoufox). Patchright and stock Playwright run them in the page's world.
_ISOLATED_INIT = weakref.WeakSet()


def mark_isolated_init(context) -> None:
    try:
        _ISOLATED_INIT.add(context)
    except TypeError:
        pass


def page_world(context, script: str) -> str:
    """`script` in the form that runs in the page's own JavaScript world."""
    try:
        isolated = context in _ISOLATED_INIT
    except TypeError:
        isolated = False
    return "mw:" + script if isolated else script


def add_page_script(context, script: str) -> None:
    """Run `script` before the page's own scripts, in the world they run in,
    in every page and frame of `context`. A guard a page must not be able to
    step around has to be installed with this, not with add_init_script: on
    Camoufox a plain init script changes objects the page never sees."""
    context.add_init_script(script)
    prefixed = page_world(context, script)
    if prefixed != script:
        # Both worlds: the page's, and the isolated one page.evaluate() runs in.
        context.add_init_script(prefixed)


def apply_stealth(context):
    """Apply JS stealth patches to a browser context.

    Call this AFTER creating the context but BEFORE navigating to any page.
    Uses add_init_script so patches run before any page JavaScript.

    Note: native patches (config, firefox_user_prefs) must be applied at
    Camoufox launch time via get_camoufox_config(). This function only
    handles the JS layer.
    """
    try:
        script = get_stealth_script()
        context.add_init_script(script)
        log.debug("Stealth JS patches applied")
    except Exception as e:
        log.warning("Failed to apply stealth patches: %s", e)


_SW_LOCK_SCRIPT = """
(() => {
  if (typeof ServiceWorkerContainer === 'undefined') return;
  const nope = function register() {
    return Promise.reject(new DOMException('Service workers are off', 'SecurityError'));
  };
  const lock = (obj) => {
    try { Object.defineProperty(obj, 'register', {value: nope, writable: false, configurable: false}); } catch (e) {}
  };
  lock(ServiceWorkerContainer.prototype);
  try { if (navigator.serviceWorker) lock(navigator.serviceWorker); } catch (e) {}
})();
"""


def apply_sw_lock(context):
    """Lock ServiceWorkerContainer.prototype.register (and the instance property)
    in every page and frame of `context`, so a page cannot register a worker whose
    fetches the domain policy never sees. JS-level hardening: Playwright's
    service_workers="block" alone only shadows navigator.serviceWorker.register.
    Not applied to a context Fantoma attached to over cdp_url."""
    try:
        add_page_script(context, _SW_LOCK_SCRIPT)
    except Exception as e:
        log.warning("Failed to apply service worker lock: %s", e)
