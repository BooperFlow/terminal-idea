"""More of the debugger: a function starts again, memory is watched, a program is recorded and goes back.

- Restart Frame: Java drops the frames and calls the method again; Node.js does it itself; Python jumps to the first line of the
  function that is running; gdb goes back to the call in a recording and steps into it again.
- Watch Memory: gdb stops when an expression is written or read (hardware watchpoints); lldb-dap through data breakpoints.
- Recording: gdb's own process record from a stop on (small programs), or rr for the whole program; then the program
  steps and runs backwards.
"""
import shutil
import sys

from .i18n import trm
from .widgets import Field, InputDialog, ListItem, ListPopup

GDB_LANGS = ('c', 'cpp', 'rust', 'go', 'asm')


def rr_ready():
    """-> None when rr can record here, or why not."""
    if not sys.platform.startswith('linux'):
        return 'rr records programs on Linux only'
    if not shutil.which('rr'):
        return 'rr is not installed: sudo apt install rr'
    try:
        with open('/proc/sys/kernel/perf_event_paranoid') as f:
            level = int(f.read().strip())
    except (OSError, ValueError):
        level = 0
    if level > 1:
        return 'rr needs the performance counters: sudo sysctl kernel.perf_event_paranoid=1'
    return None


class DebugMoreMixin:
    def restart_frame_action(self):
        s = self.debug
        if not (s and s.suspended):
            self.status('Stop the program first (a breakpoint, or Pause)')
            return
        f = s.current_frame()
        if s.restart_frame():
            self.status('%s starts again' % (f.name.split(':')[0] if f else 'The function'))

    NOT_CALLS = frozenset('if for while switch return catch elif sizeof typeof new not and or in is with assert await yield print_function'.split())

    def calls_on_line(self):
        """The functions called on the line where the program stopped, in order: name( or obj.name("""
        import re
        s = self.debug
        loc = s.location if s else None
        b = next((x for x in self.buffers if loc and x.path == loc[0]), None)
        if b is None or not 0 <= loc[1] < len(b.lines):
            return []
        line = re.sub(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'', '""', b.lines[loc[1]])     # not what strings say
        line = re.split(r'\s(?:#|//)', line)[0]
        found = []
        for m in re.finditer(r'(?<![\w$])(new\s+)?([A-Za-z_$][\w$]*)\s*\(', line):
            name = m.group(2)
            if m.group(1) or name in self.NOT_CALLS or name in found:
                continue
            found.append(name)
        return found

    def smart_step_into(self):
        """Shift+F7: which of the calls of the line to step into."""
        s = self.debug
        if not (s and s.suspended):
            self.status('Stop the program first (a breakpoint, or Pause)')
            return
        calls = self.calls_on_line()
        if not calls:
            s.step('into')
            return
        if len(calls) == 1:
            s.smart_step(calls[0])
            return
        self.popups.append(ListPopup('Step Into', [ListItem(c + '()', '', c, 'method') for c in calls], lambda it: s.smart_step(it.value), width=50))

    def step_back(self, kind):
        s = self.debug
        if not (s and s.active):
            self.status('Start the debugger first (Shift+F9)')
            return
        s.step_back(kind)

    def record_action(self):
        s = self.debug
        if not (s and s.active):
            self.status('Debug a C, C++, Rust or Go program and stop it where the recording begins', error=True)
            return
        if s.record():
            self.status('Recorded from here: Step Back and Continue Backwards go back (b and B in the Debug window); the program runs slower')

    def debug_with_rr(self):
        """The whole program is recorded with rr, then replayed in gdb: forwards and backwards, as often as needed."""
        why = rr_ready()
        if why:
            self.status(why, error=True)
            return
        b = self.buf
        if not b or b.lang not in GDB_LANGS:
            self.status('Open a C, C++, Rust or Go program', error=True)
            return
        self.rr_next = True
        try:
            self.action_debug()
        finally:
            if not (self.debug and self.debug.active):      # it did not start (or waits for a build): the next Debug is an ordinary one
                self.rr_next = getattr(self, 'build_running', False)

    def watch_memory_dialog(self):
        s = self.debug
        items = [ListItem(trm('New Watchpoint…'), trm('stops when an expression changes or is read'), 'new', 'action')]
        kinds = {'write': 'is written', 'read': 'is read', 'access': 'is read or written'}
        for number, expr, kind in (s.watchpoints if s else []):
            items.append(ListItem(expr, trm(kinds[kind]) + ' · ' + trm('Enter removes it'), number, 'field'))

        def pick(it):
            if it.value == 'new':
                self.new_watchpoint_dialog()
            elif s:
                s.remove_watchpoint(it.value)
                self.status('%s is not watched any more' % it.label)
        self.popups.append(ListPopup('Watch Memory', items, pick, width=80))

    def new_watchpoint_dialog(self, expr=None):
        s = self.debug
        if not (s and s.suspended):
            self.status('Stop the program first: the expression is read where it stops', error=True)
            return
        if expr is None:
            b = self.buf
            expr = b.sel_text() if b and b.sel() and b.sel()[0][0] == b.sel()[1][0] else ''
            if not expr and b:
                from .util import word_bounds
                a, e = word_bounds(b.lines[b.row], b.col)
                expr = b.lines[b.row][a:e]
        kinds = ['is written', 'is read', 'is read or written']

        def ok(vals):
            if not vals[0].strip():
                return 'Type an expression, like count or p->next'
            number = s.add_watchpoint(vals[0].strip(), ('write', 'read', 'access')[kinds.index(vals[1])])
            if number is not None:
                self.status('The program stops when %s %s' % (vals[0].strip(), trm(vals[1])))
            return None
        self.popups.append(InputDialog('New Watchpoint', [Field('Expression:', expr), Field('Stop when it:', choices=kinds)], ok, width=72,
                                       hint='C, C++, Rust, Go: a variable, a field, *pointer · hardware watchpoints: a few at once'))

    # ---------- the Debug window
    def debug_key(self, k):
        s = self.debug
        if s is not None and s.pane in ('frames', 'vars'):
            if k == 'r' and s.pane == 'frames':
                if s.suspended and s.sel['frames'] != s.frame_idx:
                    s.select_frame(s.sel['frames'])
                self.restart_frame_action()
                return
            if k == 'b':
                self.step_back('over')
                return
            if k == 'B':
                self.step_back('continue')
                return
            if k == 'w' and s.pane == 'vars':
                rows = s.flat_vars()
                i = s.sel['vars']
                if 0 <= i < len(rows) and rows[i].depth == 0 and rows[i].name:
                    self.new_watchpoint_dialog(rows[i].name)
                else:
                    self.new_watchpoint_dialog()
                return
        return super().debug_key(k)

    def extra_keys(self):
        keys = super().extra_keys()
        keys['S-F7'] = self.smart_step_into
        return keys

    def menus_base(self):
        menus = super().menus_base()
        s = self.debug
        for title, items in menus:
            if title != 'Run':
                continue
            at = next((i for i, it in enumerate(items) if it and it[0] == 'Step Out'), None)
            if at is None:
                continue
            extra = [('Smart Step Into', 'Shift+F7', self.smart_step_into), ('Restart Frame', 'r in Debug', self.restart_frame_action)]
            if s and s.active and s.reversible:
                extra += [('Step Back', 'b in Debug', lambda: self.step_back('over')), ('Step Back Into', '', lambda: self.step_back('into')),
                          ('Step Back Out', '', lambda: self.step_back('out')), ('Continue Backwards', 'B in Debug', lambda: self.step_back('continue'))]
            elif s and s.active and getattr(s.backend, 'record', None):
                extra.append(('Record from Here', '', self.record_action))
            if sys.platform.startswith('linux') and shutil.which('rr') and not (s and s.active):
                extra.append(('Debug with Recording (rr)', '', self.debug_with_rr))
            extra.append(('Watch Memory…', 'w in Debug', self.watch_memory_dialog))
            items[at + 1:at + 1] = extra
        return menus
