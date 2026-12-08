"""Human-like behaviour for accessibility-first browser automation.

No mouse movement or wheel events. Timing only: typing cadence,
action pauses, and reading delays. Modelled on keystroke dynamics
research (Killourhy & Maxion 2009, CMU keystroke dataset).
"""

import random
import time


# Average inter-key intervals by key pair type (milliseconds).
# Based on keystroke dynamics research — fast typist profile (~60 WPM).
_SAME_HAND = (0.04, 0.10)      # e.g. 'er', 'we' — same hand, fast
_ALT_HAND = (0.06, 0.14)       # e.g. 'th', 'an' — alternating hands, medium
_SAME_FINGER = (0.10, 0.20)    # e.g. 'ed', 'ce' — same finger, slow

# Rough left/right hand mapping for QWERTY
_LEFT = set("qwertasdfgzxcvb12345`~!@#$%")
_RIGHT = set("yuiophjklnm67890-=[]\\;',./^&*()")

# Common same-finger pairs (approximate)
_SAME_FINGER_PAIRS = {
    "ed", "de", "ce", "ec", "rf", "fr", "tg", "gt", "ws", "sw",
    "uj", "ju", "ik", "ki", "ol", "lo", "mn", "nm", "hy", "yh",
}


def _key_pair_delay(prev: str, curr: str) -> float:
    """Return a delay based on the key pair — not uniform randomness."""
    pair = (prev + curr).lower()
    if pair in _SAME_FINGER_PAIRS:
        base = random.uniform(*_SAME_FINGER)
    elif prev.lower() in _LEFT and curr.lower() in _RIGHT:
        base = random.uniform(*_ALT_HAND)
    elif prev.lower() in _RIGHT and curr.lower() in _LEFT:
        base = random.uniform(*_ALT_HAND)
    else:
        base = random.uniform(*_SAME_HAND)

    # Word boundary — space gets a natural pause
    if curr == " ":
        base += random.uniform(0.02, 0.08)

    # 4% chance of micro-hesitation (mistype-correct, thinking)
    if random.random() < 0.04:
        base += random.uniform(0.2, 0.6)

    return base


class Humanizer:
    """Generates human-like timing for keyboard-only interaction."""

    def __init__(
        self,
        action_delay=(0.5, 1.5),
        scroll_delay=(0.3, 0.8),
        reading_pause_range=(1.0, 2.5),
    ):
        self.action_delay = action_delay
        self.scroll_delay = scroll_delay
        self.reading_pause_range = reading_pause_range
        # How to wait. The engine sets this to its pause(), which keeps the
        # browser's requests moving; None means a plain sleep.
        self.sleep = None
        # The earliest moment the next action may go (time.monotonic()).
        self._not_before = 0.0

    def _wait(self, seconds: float) -> None:
        (self.sleep or time.sleep)(seconds)

    # The two pauses below are booked, not slept. They used to run before the
    # result of the action went back to the caller, so an agent that then
    # thought for two seconds paid for the gap twice: a click took 1.6-3.3 s
    # and a page change 4.8 s, against 0.45 s and 1.5 s without them (measured
    # 2026-12-08). wait_turn(), called as the next action starts, sits out
    # only what the caller has not already spent.

    def _book(self, seconds: float) -> None:
        self._not_before = max(self._not_before, time.monotonic() + seconds)

    def wait_turn(self) -> None:
        """Before an action: wait out what is left of the gap the last one booked."""
        left = self._not_before - time.monotonic()
        self._not_before = 0.0
        if left > 0:
            self._wait(left)

    def action_pause(self):
        """After an action: the next one goes no sooner than a person could decide on it."""
        self._book(random.uniform(*self.action_delay))

    def type_char_delay(self, prev_char: str = "", curr_char: str = "") -> float:
        """Return delay for one keystroke based on the key pair."""
        if prev_char and curr_char:
            return _key_pair_delay(prev_char, curr_char)
        # Fallback if no context
        return random.uniform(0.05, 0.14)

    def reading_pause(self):
        """After a page load: the next action goes no sooner than a person could
        have taken the new page in."""
        self._book(random.uniform(*self.reading_pause_range))
