"""Several programs under the debugger at once (a server and its client, services, child processes of Python).

`self.debug` stays the session the debugger commands go to; every session that is started is kept in `debug_sessions`.
Debugging another program leaves the running ones alone; a program that stops at a breakpoint becomes the current one.
Breakpoints are given to every session of their language. The Debug window shows the sessions as tabs.
"""
import functools
import os

from .languages import lang_of

FAMILY = {'java': 'java', 'kotlin': 'java', 'python': 'python', 'javascript': 'js', 'typescript': 'js',
          'c': 'native', 'cpp': 'native', 'rust': 'native', 'go': 'native', 'asm': 'native'}


class MultiDebugMixin:
    @property
    def debug(self):
        return self.__dict__.get('_debug')

    @debug.setter
    def debug(self, session):
        self.__dict__['_debug'] = session
        if session is None:
            return
        sessions = self.debug_sessions
        if session not in sessions:
            session.console = getattr(self, 'run_console', None)     # each program has its own output
            sessions.append(session)

    @property
    def debug_sessions(self):
        return self.__dict__.setdefault('_debug_sessions', [])

    def live_sessions(self):
        return [s for s in self.debug_sessions if s.active]

    def session_name(self, s):
        rc = getattr(s.backend, 'rc', {}) or {}
        return rc.get('name') or os.path.basename(rc.get('file') or '') or 'program'

    def switch_debug(self, s, quiet=False):
        """The debugger commands, the Debug window and the console go to the program of this session."""
        if s is None or s is self.debug:
            return
        self.__dict__['_debug'] = s
        if getattr(s, 'console', None) is not None:
            self.run_console, self.run_scroll = s.console, 0
        program = getattr(s.backend, 'program', None)
        if program is not None:
            self.run_session = program
        if s.suspended and s.location:
            super().debug_suspended(s)                  # shown again (its hit is not counted again)
        if not quiet:
            self.status('Debugging %s' % self.session_name(s))
        self.dirty = True

    def next_debug_session(self):
        live = self.live_sessions()
        if len(live) < 2:
            self.status('Only one program is debugged')
            return
        i = live.index(self.debug) if self.debug in live else -1
        self.switch_debug(live[(i + 1) % len(live)])

    # ---------- starting another program leaves the others alone
    def run_config_now(self, rc, debug=False):
        s = self.debug
        if debug and s is not None and s.active and self.session_name(s) != rc.get('name'):
            keep_run = self.run_session
            self.__dict__['_debug'] = None
            self.run_session = None
            try:
                return super().run_config_now(rc, debug)
            finally:
                if self.__dict__.get('_debug') is None:            # not started (yet): a build comes first
                    self.__dict__['_debug'] = s
                if self.run_session is None:
                    self.run_session = keep_run
        return super().run_config_now(rc, debug)

    def debug_suspended(self, s):
        if s is not self.debug and s in self.debug_sessions and s.active:
            self.switch_debug(s, quiet=True)                        # the one that stops is shown
            self.status('%s stopped' % self.session_name(s))
            return
        return super().debug_suspended(s)

    def debug_terminated(self, s, code):
        sessions = self.debug_sessions
        if s in sessions:
            sessions.remove(s)
        if hasattr(s.backend, 'close_children'):
            s.backend.close_children()
        others = self.live_sessions()
        if s is self.debug and others:
            self.switch_debug(others[-1], quiet=True)
            self.status('%s has ended; debugging %s' % (self.session_name(s), self.session_name(others[-1])))
            return None
        return super().debug_terminated(s, code)

    def debug_child(self, parent, conn):
        """A Python program started by a debugged one has connected: a session of its own, shown when it stops."""
        import threading
        from .debugger import DebugSession
        ChildBackend, ChildProgram = _child_classes()
        ps = parent.session
        console = getattr(ps, 'console', None) or self.run_console
        rc = dict(parent.rc, name='%s › child' % self.session_name(ps))
        backend = ChildBackend(self, rc)
        session = DebugSession(self, backend)
        session.pane = 'vars'
        session.console = console
        backend.wfile = conn.makefile('w', encoding='utf-8')

        def exited(prog):
            if session.active:
                session.on_terminated(prog.exit_code)
        backend.program = ChildProgram(self, console, exited, backend)
        self.debug_sessions.append(session)

        def read():
            backend._read(conn.makefile('r', encoding='utf-8'))
            backend.program.finished(backend.exit_code)
        threading.Thread(target=read, daemon=True).start()
        self.dirty = True
        return session

    def multidebug_tick(self):
        """A program that has ended while its session was not the current one: its session ends too."""
        for s in list(self.debug_sessions):
            program = getattr(s.backend, 'program', None)
            if s.active and s is not self.debug and program is not None and not program.alive:
                s.on_terminated(getattr(program, 'exit_code', None))

    # ---------- breakpoints for every program of their language
    def toggle_breakpoint(self, row=None, b=None):
        res = super().toggle_breakpoint(row, b)
        b = b or self.buf
        if b is None or not b.path:
            return res
        row = b.row if row is None else row
        fam = FAMILY.get(b.lang or lang_of(b.path) or '')
        on = row in self.breakpoints.get(b.path, {})
        for s in self.live_sessions():
            if s is self.debug:
                continue
            if FAMILY.get((getattr(s.backend, 'rc', {}) or {}).get('lang', 'java')) != fam:
                continue
            if on:
                s.set_breakpoint(b.path, row, self.breakpoints[b.path][row])
            else:
                s.remove_breakpoint(b.path, row)
        return res

    def stop_services(self):
        for s in list(self.debug_sessions):
            if s.active and s is not self.debug:
                try:
                    s.stop()
                except Exception:  # noqa: BLE001
                    pass
        self.debug_sessions.clear()
        return super().stop_services()

    def draw_debug_tabs(self, y, x0, w):
        """The programs that are debugged, when there are several. -> True when drawn."""
        live = self.live_sessions()
        if len(live) < 2:
            return False
        t = self.theme
        self.put(y, x0, ' ' * w, t.attr('dim', 'panel_bg'))
        x = x0 + 1
        for s in live:
            mark = '⏸' if s.suspended else '▶'
            text = ' %s %s ' % (mark, self.session_name(s))
            cur = s is self.debug
            if x + len(text) >= x0 + w:
                break
            self.put(y, x, text, t.attr('bright' if cur else 'dim', 'tab_active_bg' if cur else 'panel_bg', 'b' if cur else ''))
            self.click.append((y, x, x + len(text), lambda s=s: self.switch_debug(s)))
            x += len(text) + 1
        return True

    def menus_base(self):
        menus = super().menus_base()
        if len(self.live_sessions()) > 1:
            for title, items in menus:
                if title == 'Run':
                    at = next((i for i, it in enumerate(items) if it and it[0] == 'Stop'), len(items) - 1)
                    items.insert(at + 1, ('Next Debugged Program', '', self.next_debug_session))
        return menus


@functools.lru_cache(maxsize=None)
def _child_classes():
    from .debugger import PythonBackend
    from .livedebug import AttachedProgram

    class ChildBackend(PythonBackend):
        """A Python process started by the program that is debugged; it has connected by itself."""
        exit_code = None
        pid = None

        def _event(self, m):
            if m.get('event') == 'started':
                self.pid = m.get('pid')
                argv = m.get('argv') or []
                script = next((a for a in argv[1:] if not a.startswith('-')), '')
                self.rc = dict(self.rc, name='%s [%s]' % (os.path.basename(script) or 'python', self.pid))
                self.app.post(lambda: setattr(self.app, 'dirty', True))
            return super()._event(m)

        def stop(self):
            if self.program:
                self.program.stop()

    class ChildProgram(AttachedProgram):
        """Stop ends the process (it was not started by hand)."""

        def __init__(self, app, console, on_exit, backend):
            super().__init__(app, console, on_exit, lambda: backend._req('detach', timeout=3))
            self.backend = backend

        @property
        def alive(self):
            return self.exit_code is None

        def finished(self, code):
            if self.exit_code is None:
                self.exit_code = code
                self.app.post(lambda: self.on_exit and self.on_exit(self))

        def stop(self):
            pid = self.backend.pid
            if self.exit_code is None and pid:
                import signal
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            if self.exit_code is None:
                self.finished(None)

    return ChildBackend, ChildProgram

