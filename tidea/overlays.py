"""Work that must not delay typing: decorations of the text (unused names, git marks, parameter hints) and completion.

A decoration that takes a few milliseconds is computed while drawing. A slower one is computed in a background thread once
typing pauses; until then the previous result is drawn, moved along with the lines."""
import threading
import time

from .highlight import Highlighter

PAUSE = 0.2          # seconds without an edit before background work starts
FAST_MS = 5
FLUSH_KEYS = {'Enter', 'Tab', 'Up', 'Down', 'C-n', 'C-p', 'PgUp', 'PgDn'}        # keys that act on the completion list


class Snapshot:
    """What the analysis needs from a buffer, safe to read in another thread."""

    def __init__(self, b):
        self.lines = list(b.lines)
        self.path, self.lang, self.syntax, self.is_java = b.path, b.lang, b.syntax, b.is_java
        self.version, self.uid, self.row, self.col = b.version, b.uid, b.row, b.col
        self.hl = Highlighter(self)

    def text(self):
        return '\n'.join(self.lines)


def shift_rows(rows, row, delta):
    """{row: value} after delta lines were inserted (or removed) below row."""
    res = {}
    for r, v in rows.items():
        if r > row:
            if r + delta <= row:
                continue                 # its line was removed
            r += delta
        res[r] = v
    return res


class OverlayMixin:
    def overlay(self, b, slot, key, compute, empty, background=True, slow=False):
        """Result of compute(snapshot) for key, or the latest one while the new one is not ready.
        slow: known to take long, also the first time. background=False: compute reads data of the main thread; it only waits for a pause."""
        ent = b.overlays.get(slot)
        if ent is not None and ent['key'] == key:
            return ent['value']
        if ent is None:
            ent = b.overlays[slot] = {'key': None, 'value': empty, 'ms': 0 if len(b.lines) < 1500 and not slow else 99, 'busy': False}
        if ent['ms'] < FAST_MS and not slow or (not background and time.time() - b.edit_time >= PAUSE):
            self._overlay_run(ent, key, compute, b)
        elif ent['busy'] or time.time() - b.edit_time < PAUSE:
            self.overlay_wait = True
        else:
            ent['busy'] = True
            snap = Snapshot(b)
            threading.Thread(target=self._overlay_work, args=(b, ent, key, compute, snap), daemon=True).start()
        return ent['value']

    def _overlay_run(self, ent, key, compute, source):
        t = time.perf_counter()
        try:
            value = compute(source)
        except Exception:  # noqa: BLE001 - decorations are optional
            self.log_error()
            value = ent['value']
        ent.update(key=key, value=value, ms=(time.perf_counter() - t) * 1000)

    def _overlay_work(self, b, ent, key, compute, snap):
        res = {'key': None, 'value': ent['value'], 'ms': 0}
        self._overlay_run(res, key, compute, snap)

        def done():
            ent['busy'] = False
            if b.version == snap.version:
                ent.update(res)
        self.post(done)

    def overlay_tick(self):
        """Typing paused: draw again, which starts the postponed work."""
        b = self.buf
        if b is not None and b.lang == 'python' and self.intel and not self.jedi_warm:
            self.jedi_warm = True
            snap, intel = Snapshot(b), self.intel
            threading.Thread(target=lambda: intel.warm_up(snap), daemon=True).start()
        if self.overlay_wait and b is not None and time.time() - b.edit_time >= PAUSE:
            self.overlay_wait = False
            self.dirty = True

    @staticmethod
    def shift_overlays(b, row, delta):
        for slot, ent in b.overlays.items():
            v = ent['value']
            if slot == 'git':
                ent['value'] = (shift_rows(v[0], row, delta), set(shift_rows(dict.fromkeys(v[1]), row, delta)))
            elif slot in ('unused', 'overrides'):
                ent['value'] = shift_rows(v, row, delta)

    # ---------------------------------------------------------------- completion
    def completion_keypress(self, k):
        """Before a key is handled: what was requested for the text before it is outdated."""
        if k in ('FocusIn', 'FocusOut', 'Resize'):
            return
        if isinstance(k, str) and k in FLUSH_KEYS and self.buf is not None and self.buf.is_java:
            self.completion_tick()
        elif k == 'Tab' and self.focus == 'editor' and not self.completion and not self.popups:
            # "are", Tab: the list is on its way, and Tab is meant for it
            end = time.time() + 0.7
            while (self.completion_due or self.completion_busy) and not self.completion and time.time() < end:
                self.completion_tick()
                self.process_queue()
                time.sleep(0.005)
        self.completion_token += 1
        self.completion_due = False

    def request_completion(self):
        """Show the suggestions when the typed character is on the screen."""
        self.completion_due = True
        self.filter_completion()

    def filter_completion(self):
        """The open list follows the typed characters at once; the new suggestions replace it when they are ready."""
        from .util import fuzzy
        b, c = self.buf, self.completion
        if not c:
            return
        prefix = b.lines[b.row][c.start_col:b.col]
        if b.row != c.row or b.col <= c.start_col or not prefix.replace('$', '_').isidentifier():
            self.completion = None
            return
        items = [it for it in c.items if (fuzzy(prefix, it.label) or 0) >= 4000]
        if not items:
            self.completion = None
            return
        label = c.items[c.sel].label if 0 <= c.sel < len(c.items) else None
        c.items = items
        c.sel = next((i for i, it in enumerate(items[:8]) if it.label == label), 0)
        c.top = 0

    def completion_tick(self):
        """No key is waiting: compute the requested suggestions (Java here, the rest in a thread: jedi and language servers are slow)."""
        if not self.completion_due:
            return
        b = self.buf
        if b is None or self.focus != 'editor' or self.popups or not self.intel:
            self.completion_due = False
            return
        if b.is_java:
            self.completion_due = False
            self.update_completion() if self.completion else self.trigger_completion(False)
            self.dirty = True
            return
        if self.completion_busy:
            return                               # starts when the running request is done
        self.completion_due = False
        self.completion_busy = True
        snap, token, intel = Snapshot(b), self.completion_token, self.intel
        snap.lsp_client = self.lsp_for(b)

        def work():
            try:
                res = intel.complete(snap, False)
            except Exception:  # noqa: BLE001
                self.log_error()
                res = None
            self.post(lambda: done(res))

        def done(res):
            self.completion_busy = False
            if token == self.completion_token and self.buf is b and b.version == snap.version and self.focus == 'editor' and not self.popups:
                self.show_completion(res)
        threading.Thread(target=work, daemon=True).start()
