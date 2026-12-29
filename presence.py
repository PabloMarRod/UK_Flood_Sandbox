"""Which browser tabs have the app open, and whether it may stop.

Each page sends its tab id when it opens and every 30 s after, and says so as it closes. A tab that goes silent for
`timeout` seconds counts as gone (a crashed browser sends nothing). Once no tab is left, the app waits `grace`
seconds (a reload closes one page and opens the next within that time) and for any running job, then stops.
Nothing stops before the first tab has been seen."""
import threading


class Presence:
    def __init__(self, grace=15.0, timeout=150.0):
        self.grace, self.timeout = grace, timeout
        self.tabs = {}                 # tab id -> last time it was heard from
        self.ever = False
        self.empty_since = None        # when the last tab went away
        self.lock = threading.Lock()

    def seen(self, tab, now):
        with self.lock:
            self.tabs[tab] = now; self.ever = True; self.empty_since = None

    def closed(self, tab, now):
        with self.lock:
            if self.tabs.pop(tab, None) is not None and not self.tabs:
                self.empty_since = now

    def should_stop(self, now, busy):
        with self.lock:
            for tab, last in list(self.tabs.items()):
                if now - last >= self.timeout:
                    del self.tabs[tab]
                    if not self.tabs: self.empty_since = last + self.timeout
            if not self.ever or self.tabs or self.empty_since is None:
                return False
            if busy:
                self.empty_since = max(self.empty_since, now - self.grace)   # once the job ends, stop at once
                return False
            return now - self.empty_since >= self.grace
