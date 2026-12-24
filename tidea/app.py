"""Main application: event loop, layout, rendering and key dispatch."""
import os
import queue
import shutil
import re
import sys
import threading
import time
import warnings

from . import javaparse
from .actions import ActionsMixin
from .features import FeaturesMixin
from .gitx import GitMixin, RemoteMixin
from .containers import ContainersMixin
from .servers import ServersMixin
from .treeview import TreeMixin
from .autotest import AutoTestMixin
from .gitmore import GitTools
from .folders import FoldersMixin
from .livedebug import LiveDebugMixin
from .notebook import NotebookMixin
from .bigfile import BigFileMixin, UserMessage
from .terminal import TerminalTabsMixin
from .containerwin import ContainersWindowMixin
from .debugmore import DebugMoreMixin
from .javamon import JavaMonitor
from .session import SessionPart
from .spell import SpellMixin
from .assistant import AssistantFileMixin
from .remotesync import RemoteSyncMixin
from .sqlhelp import SqlMixin
from .trust import Trust
from .views import Views
from .testdebug import TestDebugMixin, test_rows
from .runx import RunMixin
from .multidebug import MultiDebugMixin
from .liveprofile import LiveProfiler
from .nbvars import NotebookVarsMixin
from .aireview import AiReviewMixin
from .langx import LangMixin
from .debugx import DebugMixin
from .tools import ToolsMixin
from .extras import ExtrasMixin, WiringMixin
from .more import MoreMixin, MoreWiringMixin, load_user_themes
from .vim import VimMixin
from .rebase import Rebase
from .overlays import OverlayMixin
from .codeinsight import class_name
from .javatools import Console
from . import term as curses   # mouse constants (BUTTON1_PRESSED, …) keep their curses names
from .languages import OTHER_LANGS
from .project import run_entry
from .screen import Screen
from .theme import Theme
from .usages import UNUSED_DIAG
from . import editorx
from .util import Clipboard, TooSlow, clip, pad, swidth, time_limit, user_regex, vcol, col_from_vcol, cw, narrow, TAB, shorten_home
from .widgets import LineEdit
from .i18n import tr, trm
from .assistant import AI_TABS
from .assistants import icon as assistant_icon
from . import errlog

TOKSTYLE = {
    'keyword': ('keyword', ''), 'string': ('string', ''), 'escape': ('escape', ''), 'number': ('number', ''),
    'comment': ('comment', 'i'), 'doc': ('doc', 'i'), 'annotation': ('annotation', ''),
    'method_decl': ('method_decl', ''), 'constant': ('constant', 'i'), 'field': ('constant', ''),
    'punct': ('keyword', ''), 'call': ('fg', ''), 'ident': ('fg', ''), 'op': ('fg', ''),
    'self': ('constant', ''), 'builtin': ('builtin', ''),
    'log_error': ('error', 'b'), 'log_warn': ('warning', 'b'), 'log_info': ('green', ''), 'log_debug': ('dim', ''), 'log_time': ('comment', ''),
}
BOTTOM_TABS = ['Run', 'Debug', 'Karel', 'Build', 'Tests', 'Coverage', 'Profiler', 'Problems', 'Find', 'TODO', 'Git', 'HTTP', 'Database', 'Containers', 'Variables',
               'Terminal']        # then those of the assistants (AI_TABS)
OPTIONAL_TABS = ('Karel', 'Coverage', 'Profiler', 'HTTP', 'Database', 'Containers', 'Variables')
BOTTOM_ICONS = {'Run': '▶', 'Build': '⚙', 'Problems': '●', 'Find': '⌕', 'TODO': '☑', 'Terminal': '$', 'Claude': '✦', 'OpenCode': '◈', 'Debug': '✱',
                'Git': '⎇', 'Karel': '◆', 'Tests': '✓', 'Coverage': '◔', 'HTTP': '⇄', 'Database': '◇', 'Profiler': '⏱', 'Containers': '▣', 'Variables': '▦'}
LINK_RE = re.compile(r'\(([\w$]+\.java):(\d+)\)|^([^\s:]+\.java):(\d+)')


def indent_name(b):
    unit = b.indent
    return 'Tab' if unit == '\t' else '%d spaces' % len(unit)


class FindBar:
    def __init__(self, replace=False, text=''):
        self.find = LineEdit(text, select_all=True)
        self.repl = LineEdit('')
        self.replace = replace
        self.field = 0
        self.case = False
        self.regex = False
        self.words = False
        self.matches = []
        self.key_cache = None
        self.too_slow = None            # what was given up: not tried again at every key typed into the text
        self.error = ''

    def compute(self, buf):
        key = (buf.version, self.find.text, self.case, self.regex, self.words)
        if key == self.key_cache or key[1:] == self.too_slow:
            return self.matches
        self.key_cache = key
        self.matches, self.error = [], ''
        q = self.find.text
        if not q:
            return self.matches
        try:
            pat = q if self.regex else re.escape(q)
            if self.words:
                pat = r'\b' + pat + r'\b'
            big = getattr(buf, 'big', False)
            rx = user_regex(pat, 0 if self.case else re.I, in_thread=big)       # a big file is searched in a thread
            with time_limit(1.5):
                self._search(buf, rx, big)
        except TooSlow as e:
            self.matches, self.too_slow = [], key[1:]
            self.error = 'Bad regex: %s' % e
        except re.error as e:
            self.error = 'Bad regex: %s' % e
        return self.matches

    def _search(self, buf, rx, big):
        if big:
            self.key_cache = None                # the marks follow the view
            self.rx = rx
            self.matches = buf.visible_matches(rx, buf.top, 120)
            return
        for r, line in enumerate(buf.lines):
            for m in rx.finditer(line):
                if m.end() > m.start():
                    self.matches.append((r, m.start(), m.end()))
                    if len(self.matches) > 20000:
                        return


class App(RemoteSyncMixin, NotebookVarsMixin, AiReviewMixin, AssistantFileMixin, SpellMixin, DebugMoreMixin, ContainersWindowMixin, TerminalTabsMixin, BigFileMixin, NotebookMixin, FoldersMixin, AutoTestMixin, LiveDebugMixin, SqlMixin, TreeMixin, ContainersMixin, TestDebugMixin, ServersMixin, VimMixin, OverlayMixin, RemoteMixin, MoreWiringMixin, MoreMixin, WiringMixin, ExtrasMixin, ToolsMixin, FeaturesMixin, DebugMixin, LangMixin, RunMixin, MultiDebugMixin, GitMixin, ActionsMixin):
    # parts of the IDE that are objects of their own (hooks.Part), not mixins: attribute -> class
    PARTS = {'gitmore': GitTools, 'javamon': JavaMonitor, 'profiler': LiveProfiler, 'rebase': Rebase, 'session_ui': SessionPart,
             'trust': Trust, 'views': Views}

    def __init__(self, scr, path=None):
        self.term = scr
        self.parts = []
        for name, part in self.PARTS.items():
            setattr(self, name, part(self))
            self.parts.append(getattr(self, name))
        threading.excepthook = self.thread_error
        sys.setswitchinterval(0.001)     # background threads give way to the screen sooner
        from .updater import settings as _settings
        from .theme import THEMES
        try:
            load_user_themes()
        except Exception:  # noqa: BLE001
            errlog.note()
        self.theme = Theme(THEMES.get(_settings().get('theme', 'Darcula'), THEMES['Darcula']))
        # curses only reads input; frames are drawn by our own renderer (see screen.py)
        self.screen = Screen(self.theme, sys.stdout.fileno())
        self.H, self.W = scr.size()
        self.project = None
        self.buffers = []
        self.cur = -1
        self.focus = 'editor'
        self.show_project = True
        self.ignore_double = False     # the second press of a double click on a button that is gone by now
        self.project_w = 32
        self.bottom_visible = False
        self.bottom_tab = 'Run'
        self.bottom_h = 12
        self.popups = []
        self.completion = None
        self.findbar = None
        self.status_text, self.status_err, self.status_time = '', False, 0.0
        self.clipboard = Clipboard(getattr(scr, 'write', None))
        self.queue = queue.SimpleQueue()
        self.dirty = True
        self.quit = False
        self.nav_back, self.nav_fwd = [], []
        self.recent_files = []
        self.tree_sel, self.tree_top, self.tree_search = 0, 0, ''
        self.tree_nodes = []
        self.run_console = Console()
        self.run_session = None
        self.run_scroll = 0
        self.run_input = ''
        self.run_history = []
        self.lists = {'Build': [], 'Problems': [], 'Find': [], 'TODO': [], 'Git': [], 'Tests': [], 'Coverage': [], 'Database': [], 'Profiler': [], 'Containers': [], 'Variables': []}
        self.list_sel = {k: 0 for k in self.lists}
        self.list_top = {k: 0 for k in self.lists}
        self.find_title = ''
        self.terminal = None
        self.ai_chats = {}               # assistant -> its chat
        self.claude_pending = ('Claude', {}, {})
        self.usage_counts = None
        self.overlay_wait = False       # something drawn is not up to date yet (overlays.py)
        self.completion_due = self.completion_busy = self.jedi_warm = False
        self.completion_token = 0
        self._occ_cache = None
        self.debug = None
        self.breakpoints = {}           # path -> {row: condition}
        self.break_on_exceptions = True
        self.diagnostics = {}
        self.analyzer = self.intel = self.builder = None
        self.click = []
        self.follow_caret = True
        self.last_versions = None
        self.last_index_time = 0
        self.last_periodic = 0
        self.mouse_down = None
        self.last_click = (0, 0, 0.0)
        self.welcome_sel = 0
        self.git_branch = ''
        self.java_version = ''
        self.jdk = None
        self.jdk_reason = ''
        self.restart = False
        self.analysis_ms = 0
        self.spinner = 0
        self.last_run_config = None
        self.build_running = False
        self.r_project = self.r_editor = self.r_bottom = (0, 0, 0, 0)
        self.text_rect = (0, 0, 0, 0)
        self.gutter_w = 0
        self.hover = self.hover_tip = None
        self.screen_rows = []
        self.view_mode = None
        self.http_console = None
        try:
            self.load_plugins()
            self.load_user_templates()
        except Exception:  # noqa: BLE001
            self.log_error()
        if path:
            self.open_project(path)

    # ------------------------------------------------------------------ infra
    @property
    def buf(self):
        return self.buffers[self.cur] if 0 <= self.cur < len(self.buffers) else None

    def wake(self):
        self.dirty = True
        wake = getattr(self.term, 'wake', None)
        if wake:
            wake()                                  # the main loop is waiting for a key: it draws now

    def post(self, fn):
        self.queue.put(fn)
        self.wake()

    def status(self, text, error=False):
        self.status_text, self.status_err, self.status_time = text, error, time.time()
        self.dirty = True

    def put(self, y, x, text, attr=None, w=None):
        if y < 0 or y >= self.H or x >= self.W or not text:
            return
        if x < 0:
            text = text[-x:]
            x = 0
        maxw = self.W - x if w is None else min(w, self.W - x)
        if maxw <= 0:
            return
        self.screen.put(y, x, text, attr or self.theme.attr('fg', 'bg'), maxw)

    def log_error(self):
        errlog.crash()

    def thread_error(self, args):
        try:
            raise args.exc_value
        except SystemExit:
            pass
        except BaseException:  # noqa: BLE001
            self.log_error()

    # ------------------------------------------------------------------ loop
    def run(self):
        warnings.simplefilter('ignore')
        self.check_updates()
        try:
            self.sync_settings(quiet=True)
            if self.project:
                self.tip_of_the_day()
        except Exception:  # noqa: BLE001
            self.log_error()
        while not self.quit:
            if getattr(self.term, 'gone', False):           # the terminal was closed: what is edited is saved, the IDE ends
                try:
                    self.save_all(quiet=True)
                except Exception:  # noqa: BLE001
                    self.log_error()
                break
            try:
                self.process_queue()
                self.periodic()
                if self.dirty:
                    self.dirty = False
                    self.draw()
                busy = (self.analyzer and self.analyzer.running) or self.build_running or (
                    self.intel and self.intel.loading) or getattr(self, 'karel_playing', False)
                k = None
                if self.completion_due:
                    k = self.term.read_key(0)
                    if k is None:
                        self.completion_tick()
                        if self.dirty:
                            continue
                if k is None:
                    k = self.term.read_key(15 if self.completion_busy else
                                           80 if busy or (self.run_session and self.run_session.alive) else 250)
                if k is None:
                    if busy:
                        self.spinner += 1
                        self.dirty = True
                    continue
                if isinstance(k, curses.Mouse) and k.bstate & curses.HOVER:
                    self.handle_mouse(k)                # the mouse moves: the moves that have come meanwhile, one frame
                else:
                    self.dirty = True
                    self.last_activity = time.time()
                    self.hover_tip = None
                    self.handle_key(k)
                # handle the rest of a burst (wheel scrolling, key repeat, paste) before the next frame
                deadline = time.time() + 0.04
                while time.time() < deadline and not self.quit:
                    k = self.term.read_key(0)
                    if k is None:
                        break
                    if isinstance(k, curses.Mouse) and k.bstate & curses.HOVER:
                        self.handle_mouse(k)
                        continue
                    self.handle_key(k)
            except KeyboardInterrupt:
                continue
            except UserMessage as e:
                self.status(str(e), error=True)
            except Exception as e:  # noqa: BLE001 - keep the IDE alive, log the error
                self.log_error()
                self.status('Internal error: %s (see ~/.cache/terminal-idea/error.log)' % e, error=True)
        self.shutdown()

    def process_queue(self):
        while True:
            try:
                fn = self.queue.get_nowait()
            except queue.Empty:
                return
            try:
                fn()
            except UserMessage as e:
                self.status(str(e), error=True)
            except Exception as e:  # noqa: BLE001
                self.log_error()
                self.status('Internal error: %s' % e, error=True)

    def periodic(self):
        if not self.project:
            return
        self.autosave_tick()
        self.tree_git_tick()
        self.hover_tick()
        self.overlay_tick()
        self.big_tick()
        self.containers_tick()
        self.git_follow()
        self.sync_tick()
        self.multidebug_tick()
        self.session_ui.session_tick()
        b = self.buf
        if b and b.lang and self.text_rect[2]:
            self.request_lsp_inlays(b, b.top, b.top + self.text_rect[2])
            self.request_semantic(b)
        self.ghost_tick()
        if getattr(self, 'karel_playing', False):
            now = time.time()
            if now - getattr(self, '_karel_tick', 0) >= getattr(self, 'karel_speed', 0.25):
                self._karel_tick = now
                frames = getattr(self, 'karel_frames', [])
                if self.karel_pos < len(frames) - 1:
                    self.karel_pos += 1
                    self.dirty = True
                else:
                    self.karel_playing = False
        versions = tuple((b.uid, b.version) for b in self.buffers if b.lang)
        if versions != self.last_versions:
            changed = self.last_versions is not None
            self.last_versions = versions
            if changed and self.analyzer:
                self.analyzer.schedule(0.8)
            if getattr(self, 'lsp', None):
                self.lsp.sync_buffers()
        now = time.time()
        if now - self.last_periodic > 2:
            self.last_periodic = now
            self.check_external_changes()
            self.refresh_index()
            self.git_branch = self.read_git_branch()

    def refresh_index(self, force=False):
        if self.project and (force or time.time() - self.last_index_time > 1.0):
            self.last_index_time = time.time()
            p = self.project
            bufs = {b.path: b for b in self.buffers if b.is_java and b.path}
            if p.big is None:
                p.big = len(p.java_files()) > 60
            if p.big:
                p.apply_scan(bufs)                        # big project: the disk is read in the background
                p.scan_in_background(bufs, lambda: self.post(lambda: self.index_ready(p)))
                if force:
                    p.wait_index(bufs, 15)
            else:
                p.refresh_index(bufs)

    def index_ready(self, p):
        if p is self.project:
            p.apply_scan({b.path: b for b in self.buffers if b.is_java and b.path})

    def read_git_branch(self):
        g = getattr(self, 'git', None)
        try:
            with open(os.path.join(g.root if g and g.root else self.project.root, '.git', 'HEAD'), encoding='utf-8') as f:
                head = f.read().strip()
            return head.rsplit('/', 1)[-1] if head.startswith('ref:') else head[:8]
        except OSError:
            return ''

    def check_external_changes(self):
        for b in self.buffers:
            if not b.path:
                continue
            try:
                m = os.path.getmtime(b.path)
            except OSError:
                continue
            if m != b.mtime:
                b.mtime = m
                try:
                    if not b.disk_changed():
                        b.conflict = False           # only touched, or changed back
                    elif not b.modified:
                        b.reload()
                        self.status('%s reloaded from disk' % b.name)
                    else:
                        b.conflict = True
                        self.status('%s changed on disk; your unsaved edits are kept and not autosaved (Ctrl+S to choose)' % b.name,
                                    error=True)
                except OSError:
                    pass

    # ------------------------------------------------------------------ layout
    def layout(self):
        H, W = self.H, self.W
        content_h = max(1, H - 3)
        bh = 0
        if self.bottom_visible and self.project and self.view_mode != 'presentation':
            bh = max(4, min(self.bottom_h, content_h - 5))
        main_h = content_h - bh
        pw = 0
        if self.show_project and self.project and W >= 50 and not self.view_mode:
            pw = max(16, min(self.project_w, W // 2))
        top = 2
        if self.view_mode:
            top = 0
            content_h = max(1, H - 1)
            main_h = content_h - bh
        self.r_project = (top, 0, main_h, pw)
        ex = pw + 1 if pw else 0
        ew = W - ex
        self.r_structure = (0, 0, 0, 0)
        if getattr(self, 'show_structure', False) and ew >= 90 and not self.view_mode:
            sw = max(24, min(36, ew // 4))
            self.r_structure = (top, W - sw, main_h, sw)
            ew -= sw + 1
        if self.view_mode:
            cw_ = min(W, 104 if self.view_mode == 'zen' else 92)
            ex, ew = (W - cw_) // 2, cw_
        self.r_editor = (top, ex, main_h, ew)
        self.r_bottom = (top + main_h, 0, bh, W)

    # ------------------------------------------------------------------ drawing
    def draw(self):
        self.H, self.W = self.term.size()
        self.screen.resize(self.H, self.W)
        self.screen.clear()
        self.click = []
        t = self.theme
        cursor = None
        if self.H < 8 or self.W < 30:
            self.put(0, 0, 'Terminal too small', t.attr('red', 'bg'))
            self.screen.flush()
            return
        if getattr(self, 'zoomed', None) is not None:          # an assistant over the whole screen
            cursor = self.draw_zoomed()
            if self.zoomed is not None:
                self.screen.flush(cursor)
                return
        if not self.project:
            self.draw_welcome()
        else:
            self.layout()
            if not self.view_mode:
                self.draw_menubar()
                self.draw_toolbar()
            else:
                for yy in range(self.H):
                    self.put(yy, 0, ' ' * self.W, t.attr('fg', 'bg'))
            if self.r_structure[3]:
                self.draw_structure(self.r_structure)
            if self.r_project[3]:
                self.draw_project()
                y, x, h, w = self.r_project
                for r in range(h):
                    self.put(y + r, x + w, '│', t.attr('border', 'panel_bg'))
            cursor = self.draw_editors()
            if self.r_bottom[2]:
                c2 = self.draw_bottom()
                if self.focus in ('bottom',) and c2:
                    cursor = c2
            if self.view_mode != 'presentation':
                self.draw_status()
            if self.completion and self.focus == 'editor' and cursor:
                self.completion.draw(self, cursor[0], cursor[1])
        if self.project:
            self.draw_bsel()
            self.draw_hover()
        for p in self.popups:
            c = p.draw(self)
            if p is self.popups[-1]:
                cursor = c
        if not self.popups and self.focus in ('project',) or (self.popups and cursor is None):
            cursor = None
        self.draw_mouse_hover()
        self.screen.block_cursor = bool(self.project) and self.vim_block_cursor()
        self.screen.flush(cursor)
        if self.popups and hasattr(self.popups[-1], 'after_flush'):
            self.popups[-1].after_flush(self)
        if self.views.list:
            self.views.draw()                      # tool windows in windows of their own

    SELECTED_BG = ('panel_sel', 'popup_sel', 'selection')

    def draw_mouse_hover(self):
        """The button, menu item, row or tab under the mouse gets the background of hover; the text of the editor does not."""
        at = getattr(self, 'mouse_at', None)
        self.mouse_region = region = self.mouse_region_at(*at) if at else None
        if not region:
            return
        ry, x1, x2 = region
        if not 0 <= ry < self.screen.h:
            return
        row = self.screen.cells[ry]
        for i in range(max(0, x1), min(x2, self.screen.w)):
            ch, (fg, bg, fl) = row[i]
            if bg not in self.SELECTED_BG:
                row[i] = (ch, (fg, 'hover_bg', fl))

    def mouse_region_at(self, y, x):
        """(row, x1, x2) of the button, menu item, row or tab at y, x that is lit under the mouse, or None."""
        region = None
        if self.popups:
            hr = getattr(self.popups[-1], 'hover_region', None)
            region = hr(y, x) if hr else None
        else:
            for ry, x1, x2, _ in reversed(self.click):
                if ry == y and x1 <= x < x2:
                    region = (ry, x1, x2)
                    break
            py, px, ph, pw = self.r_project if self.project else (0, 0, 0, 0)
            if region is None and pw and py < y < py + ph and px <= x < px + pw and 0 <= self.tree_top + (y - py - 1) < len(self.tree_nodes):
                region = (y, px, px + pw)                   # a row of the project tree
        return region

    def resync_terminal(self):
        """After a resize or an external full-screen program: let curses clear once, then repaint everything."""
        self.term.write('\x1b[0m\x1b[2J')
        self.screen.invalidate()
        self.dirty = True

    def draw_welcome(self):
        t = self.theme
        H, W = self.H, self.W
        for y in range(H):
            self.put(y, 0, ' ' * W, t.attr('fg', 'panel_bg'))
        from .project import recent_projects
        items = [('New Project', 'Create a new Java project', 'new'), ('Open', 'Open a folder as a project', 'open'),
                 ('Clone', 'Get a project from a Git repository', 'clone')]
        for p in recent_projects():
            items.append((os.path.basename(p), shorten_home(p), p))
        self.welcome_items = items
        w = min(W - 4, 70)
        x = (W - w) // 2
        y = max(1, H // 2 - 6 - len(items) // 2)
        self.put(y, x, 'Terminal IDEA', t.attr('bright', 'panel_bg', 'b'))
        self.put(y + 1, x, tr('Java IDE for the terminal'), t.attr('dim', 'panel_bg'))
        y += 3
        for i, (label, detail, _) in enumerate(items):
            if i == 3:
                self.put(y, x, tr('Recent projects'), t.attr('dim', 'panel_bg'))
                y += 1
            sel = i == self.welcome_sel
            bg = 'panel_sel' if sel else 'panel_bg'
            icon = '+▸⎇■'[min(i, 3)]
            self.put(y, x, pad(' %s %s' % (icon, tr(label)), w), t.attr('white' if sel else 'bright', bg, 'b'))
            self.click.append((y, x, x + w, lambda i=i: self.welcome_activate(i)))
            y += 1
            self.put(y, x, pad('     ' + tr(detail), w), t.attr('bright' if sel else 'dim', bg))
            self.click.append((y, x, x + w, lambda i=i: self.welcome_activate(i)))
            y += 1
        self.put(H - 1, 1, clip(tr('↑↓ select · Enter open · N new project · O open folder · C clone · Ctrl+Q quit'), W - 2), t.attr('dim', 'panel_bg'))

    MENU_TITLES = ['File', 'Edit', 'View', 'Navigate', 'Code', 'Build', 'Run', 'Git', 'Help']

    def draw_menubar(self):
        t = self.theme
        self.put(0, 0, ' ' * self.W, t.attr('panel_fg', 'panel_bg'))
        x = 1
        self.menu_positions = []
        for i, name in enumerate(self.MENU_TITLES):
            name = tr(name)
            self.menu_positions.append(x)
            self.put(0, x + 1, name[0], t.attr('bright', 'panel_bg', 'u'))
            self.put(0, x + 2, name[1:], t.attr('panel_fg', 'panel_bg'))
            self.click.append((0, x, x + len(name) + 2, lambda i=i: self.open_menu(i)))
            x += len(name) + 2
        right = '%s — Terminal IDEA ' % self.project.name
        if self.W - swidth(right) > x + 2:
            self.put(0, self.W - swidth(right), right, t.attr('dim', 'panel_bg'))

    def draw_toolbar(self):
        t = self.theme
        bgattr = t.attr('fg', 'header_bg')
        self.put(1, 0, ' ' * self.W, bgattr)
        # right side run widget
        rc = self.project.run_config()
        cfg = rc['name'] if rc else tr('Current File')
        running = (self.run_session and self.run_session.alive) or (self.debug and self.debug.active)
        parts = [(' ▶ %s ▾ ' % cfg, t.attr('bright', 'tab_active_bg'), self.choose_run_config),
                 (' ▶ ', t.attr('green', 'header_bg', 'b'), self.action_run),
                 (' ✱ ', t.attr('yellow' if self.debug and self.debug.active else 'fg', 'header_bg', 'b'), self.action_debug),
                 (' %s ' % tr('Build'), t.attr('fg', 'header_bg'), self.action_build),
                 (' ■ ', t.attr('red' if running else 'dim', 'header_bg', 'b'), self.action_stop)]
        total = sum(swidth(p[0]) + 1 for p in parts)
        x = self.W - total - 1
        rx = x
        for text, a, cb in parts:
            self.put(1, x, text, a)
            self.click.append((1, x, x + swidth(text), cb))
            x += swidth(text) + 1
        # breadcrumbs
        crumbs = [self.project.name]
        b = self.buf
        if b and b.path:
            rel = os.path.relpath(b.path, self.project.root)
            if getattr(b, 'stream', None) or getattr(b, 'temp', False):
                crumbs.append(b.name)
            elif not rel.startswith('..'):
                crumbs += rel.split(os.sep)
            else:
                crumbs.append(b.path)
            if b.is_java:
                info = self.intel.file_context_lazy(b) if self.intel else javaparse.parse(b.text(), class_name(b.path))
                off = info.offset(b.row, b.col)
                tp = info.type_at(off)
                chain = []
                while tp:
                    chain.insert(0, tp.name)
                    tp = tp.outer
                crumbs += chain
                m = info.member_at(off)
                if m:
                    crumbs.append(m.name + '()')
        x = 1
        if not self.show_project and self.W >= 50:
            s = ' » %s ' % tr('Project')
            if x + swidth(s) + 12 > rx:      # no room: only the icon
                s = ' » '
            if x + swidth(s) < rx:
                self.put(1, x, s, t.attr('bright', 'tab_active_bg'))
                self.click.append((1, x, x + swidth(s), self.select_in_project))
                x += swidth(s) + 1
        if self.git_branch:
            s = ' ⎇ %s ' % self.git_branch
            self.put(1, x, s, t.attr('dim', 'header_bg'))
            x += swidth(s) + 1
        avail = rx - x - 2
        text = ' › '.join(crumbs)
        while swidth(text) > avail and len(crumbs) > 1:
            crumbs = crumbs[1:]
            text = '… › ' + ' › '.join(crumbs)
        self.put(1, x, clip(text, avail), t.attr('bright', 'header_bg'))

    def draw_project(self):
        t = self.theme
        y0, x0, h, w = self.r_project
        focused = self.focus == 'project'
        bg = t.attr('panel_fg', 'panel_bg')
        for r in range(h):
            self.put(y0 + r, x0, ' ' * w, bg)
        title = ' ' + tr('Project')
        if self.tree_search:
            title += '  ⌕ ' + self.tree_search
        title_bg = 'header_bg' if focused else 'panel_bg'
        self.put(y0, x0, pad(clip(title, w - 4), w), t.attr('bright', title_bg, 'b'))
        self.put(y0, x0 + w - 3, ' « ', t.attr('dim', title_bg))
        self.click.append((y0, x0 + w - 3, x0 + w, self.hide_project_click))
        self.click.append((y0, x0, x0 + w, lambda: self.set_focus('project')))
        self.follow_editor()
        self.tree_nodes = self.project.tree()
        nodes = self.tree_nodes
        self.tree_sel = max(0, min(self.tree_sel, len(nodes) - 1))
        vh = h - 1
        if self.tree_sel < self.tree_top:
            self.tree_top = self.tree_sel
        if self.tree_sel >= self.tree_top + vh:
            self.tree_top = self.tree_sel - vh + 1
        self.tree_top = max(0, min(self.tree_top, max(0, len(nodes) - vh)))
        src_roots = set(self.project.source_roots())
        open_paths = {b.path: b for b in self.buffers}
        err_files = {p for p, ds in self.diagnostics.items() if any(d.is_error for d in ds)}
        for i in range(vh):
            idx = self.tree_top + i
            if idx >= len(nodes):
                break
            n = nodes[idx]
            yy = y0 + 1 + i
            sel = idx == self.tree_sel
            rbg = ('panel_sel' if focused else 'panel_sel_inactive') if sel else 'panel_bg'
            self.put(yy, x0, ' ' * w, t.attr('fg', rbg))
            x = x0 + 1 + n.depth * 2
            if n.is_dir:
                arrow = '▾' if n.path in self.project.expanded else '▸'
                self.put(yy, x, arrow, t.attr('dim', rbg))
                is_src = n.path in src_roots
                excl = self.project.is_excluded(n.path) and n.depth == 1
                col = 'blue' if is_src else 'keyword' if excl else 'yellow' if n.depth else 'bright'
                self.put(yy, x + 2, '■', t.attr(col, rbg))
                label = n.name
                if n.depth == 0:
                    label += '  ' + (self.short_root() if n.path == self.project.root else shorten_home(os.path.dirname(n.path)))
                self.put(yy, x + 4, clip(label, max(0, x0 + w - x - 5)), t.attr('white' if sel else self.tree_git.get(n.path, 'panel_fg'), rbg, 'b' if n.depth == 0 else ''))
            else:
                icon, icol = self.file_icon(n.path)
                self.put(yy, x + 2, icon, t.attr(icol, rbg, 'b'))
                b = open_paths.get(n.path)
                name = n.name[:-5] if n.name.endswith('.java') and icon in 'CIER▶' else n.name
                if b and b.modified:
                    name += ' *'
                col = 'red' if n.path in err_files else 'white' if sel and focused else self.tree_git.get(n.path, 'white' if sel else 'panel_fg')
                flags = 'u' if n.path in err_files else ''
                self.put(yy, x + 4, clip(name, max(0, x0 + w - x - 5)), t.attr(col, rbg, flags))

    def short_root(self):
        return shorten_home(self.project.root)

    def file_icon(self, path):
        if path.endswith('.java'):
            info = self.project.file_info(path)
            if info and info.types:
                if any(run_entry(x) is not None for x in info.types):
                    return '▶', 'green'
                tp = info.types[0]
                return {'interface': ('I', 'green'), 'enum': ('E', 'yellow'), 'record': ('R', 'blue'),
                        'annotation': ('@', 'green')}.get(tp.kind, ('C', 'blue'))
            return 'J', 'blue'
        if path.endswith(('.py', '.pyw')):
            return 'P', 'yellow'
        if path.endswith('.c'):
            return 'c', 'blue'
        if path.endswith(('.cpp', '.cc', '.cxx', '.c++')):
            return '+', 'blue'
        if path.endswith(('.h', '.hpp', '.hh', '.hxx')):
            return 'h', 'green'
        if path.endswith('.go'):
            return 'G', 'blue'
        if path.endswith(('.js', '.mjs', '.cjs', '.jsx')):
            return 'J', 'yellow'
        if path.endswith(('.ts', '.mts', '.cts', '.tsx')):
            return 'T', 'blue'
        if path.endswith(('.kt', '.kts')):
            return 'K', 'constant'
        if path.endswith('.rs'):
            return 'R', 'red'
        if path.lower().endswith(('.asm', '.nasm', '.s')):
            return 'A', 'green'
        if path.endswith('.jar'):
            return '▤', 'yellow'
        if path.endswith(('.md', '.txt')):
            return '≡', 'dim'
        if path.endswith(('.xml', '.gradle', '.kts', '.properties', '.json', '.yml', '.yaml')):
            return '⚙', 'dim'
        if path.endswith(('.w', '.kwld')):
            return '◆', 'green'
        return '≡', 'dim'

    # -------------------------------------------------------------- editor view
    def draw_editors(self):
        """One editor, or two panes when the editor is split."""
        sp = getattr(self, 'split', None)
        if sp and (sp['buf'] not in self.buffers or not self.buf):
            self.split = sp = None
        y, x, h, w = self.r_editor
        b = self.buf
        if b and getattr(b, 'md_preview', False) and w >= 50 and not sp:
            wl = w // 2
            self.r_editor = (y, x, h, wl)
            cur = self.draw_editor()
            for r in range(h):
                self.put(y + r, x + wl, '│', self.theme.attr('border', 'bg'))
            self.draw_md_preview((y, x + wl + 1, h, w - wl - 1), b)
            return cur
        if not sp or w < 60:
            return self.draw_editor()
        wl = w // 2
        left, right = (y, x, h, wl), (y, x + wl + 1, h, w - wl - 1)
        inactive, active = (left, right) if sp.get('left') else (right, left)
        a = self.buf
        a_state = self._view(a)
        saved = (self.cur, self.focus, self.findbar, self.completion, self.follow_caret)
        other = sp['buf']
        self.cur = self.buffers.index(other)
        self._apply_view(other, sp['state'])
        self.focus, self.findbar, self.completion, self.follow_caret = 'none', None, None, False
        self.r_editor = inactive
        nclick = len(self.click)
        self.draw_editor()
        sp['state'] = self._view(other)
        del self.click[nclick:]
        iy, ix, ih, iw = inactive
        for r in range(ih):
            self.click.append((iy + r, ix, ix + iw, self.split_swap))
        self.cur, self.focus, self.findbar, self.completion, self.follow_caret = saved
        self._apply_view(a, a_state)
        for r in range(h):
            self.put(y + r, x + wl, '│', self.theme.attr('border', 'bg'))
        self.r_editor = active
        return self.draw_editor()

    def draw_editor(self):
        t = self.theme
        y0, x0, h, w = self.r_editor
        bg = t.attr('fg', 'bg')
        for r in range(h):
            self.put(y0 + r, x0, ' ' * w, bg)
        self.draw_tabs(y0, x0, w)
        b = self.buf
        fb_h = 0
        cursor = None
        if self.findbar and b:
            fb_h = 2 if self.findbar.replace else 1
            c = self.draw_findbar(y0 + 1, x0, w, b)
            if self.focus == 'find':
                cursor = c
        ty = y0 + 1 + fb_h
        th = h - 1 - fb_h
        header = getattr(b, 'header', None) if b else None
        if header:                                      # the columns of a log shown as a table
            gwidth = len(str(b.number(len(b.lines) - 1) if getattr(b, 'big', False) else len(b.lines))) + 5
            self.put(ty, x0, ' ' * w, t.attr('bright', 'header_bg', 'b'))
            self.put(ty, x0 + gwidth, header[b.hscroll:], t.attr('bright', 'header_bg', 'b'), w=w - gwidth - 1)
            ty, th = ty + 1, th - 1
        if not b:
            self.draw_empty_editor(ty, x0, th, w)
            return cursor
        n = len(b.lines)
        big = getattr(b, 'big', False)
        gw = len(str(b.number(n - 1) if big else n)) + 5      # [breakpoint][run/problem][change mark][line number][space]
        self.gutter_w = gw
        tx = x0 + gw
        tw = max(1, w - gw - 1)
        self.text_rect = (ty, tx, th, tw)
        if self.follow_caret:
            self.ensure_visible(b, th, tw)
        b.top = max(0, min(b.top, max(0, n - 1)))
        f = self._editor_frame(b, th, big)
        aw = self._draw_blame(b, ty, x0, th)
        if aw:
            x0, tx, tw = x0 + aw, tx + aw, max(1, tw - aw)
            self.text_rect = (ty, tx, th, tw)
        rows = self._editor_rows(b, th, tw, f)
        for r in range(th):
            y = ty + r
            self.put(y, x0, ' ' * gw, f.gbg)
            if r >= len(rows):
                continue
            li, c1, c2 = rows[r]
            ds = f.diag_by_line.get(li)
            if ds:
                ds = [d for d in ds if d.is_error or not (d.code == 'unnecessary' or UNUSED_DIAG.search(d.message))] or None
            fe = editorx.folds(b).get(li) if f.has_folds else None
            if c1 == 0:
                self._draw_gutter_row(b, li, y, x0, gw, big, ds, fe, f)
            line_bg = 'exec_bg' if li == f.exec_row else ('bp_bg' if li in f.bps and not f.muted and
                                                           f.bp_props.get((b.path, li), {}).get('enabled', True) else None)
            hints = () if f.wrap else self.inlay_hints(b, li)
            self.draw_text_line(b, li, y, tx, tw, li == b.row, f.sel, f.match_by_line.get(li), ds, f.braces, line_bg=line_bg,
                                fades=f.fades.get(li), usages=f.usage_rows.get(li), hints=hints, seg=(c1, c2) if f.wrap else None,
                                guide=f.unit if f.guides else 0, depth0=f.depths[li] if f.depths and li < len(f.depths) else None,
                                typos=self.spell_marks(b, li) if c1 == 0 or f.wrap else ())
            self._draw_line_extras(b, li, y, tx, tw, c1, c2 is None or c2 >= len(b.lines[li]), fe, hints, f)
        sticky = self._draw_sticky(b, ty, x0, gw, tx, tw, f)
        self.draw_scrollbar(b, ty, x0 + w - 1, th, f.occ)
        self._draw_inspection(b, ty, x0, w)
        if self.focus == 'editor':
            cursor = self._editor_cursor(b, rows, ty, tx, tw, len(sticky)) or cursor
        return cursor

    def _editor_frame(self, b, th, big):
        """What every line of this frame of the editor needs: matches, problems, breakpoints, marks."""
        from types import SimpleNamespace
        f = SimpleNamespace(big=big)
        f.sel = b.sel()
        f.match_by_line = {}
        for m in (self.findbar.compute(b) if self.findbar else []):
            if b.top <= m[0] < b.top + th:
                f.match_by_line.setdefault(m[0], []).append(m)
        f.diag_by_line = {}
        for d in b.diags:
            f.diag_by_line.setdefault(d.row, []).append(d)
        f.braces = self.brace_match(b)
        f.run_rows = self._run_rows(b)
        f.gbg = self.theme.attr('line_no', 'gutter_bg')
        f.fades, f.usage_rows, f.occ = self.usage_overlays(b)
        f.vcs, f.vcs_del = self.vcs_marks(b) if hasattr(self, 'vcs_marks') and getattr(self, 'git', None) else ({}, set())
        f.bps = self.breakpoints.get(b.path, {}) if b.path else {}
        f.bp_props = getattr(self, 'bp_props', {})
        f.muted = getattr(self, 'bp_muted', False)
        f.dbg = self.debug if self.debug and self.debug.active else None
        f.exec_row = f.dbg.location[1] if f.dbg and f.dbg.location and f.dbg.location[0] == b.path else None
        f.inline = f.dbg.inline_values() if f.exec_row is not None else {}
        f.has_folds = bool(editorx.folds(b))
        f.wrap = getattr(b, 'soft_wrap', False)
        if f.wrap:
            b.hscroll = 0
        f.extra = editorx.carets(b)
        f.guides = self.view_opt('indent_guides') and b.lang is not None
        f.unit = self.indent_unit(b) if f.guides else 4
        f.depths = self.bracket_depths(b) if self.view_opt('rainbow') and b.lang and len(b.lines) < 20000 else None
        f.bms = self._bm().get(b.path, {}) if b.path else {}
        f.ovr = self.override_marks(b)
        return f

    def _run_rows(self, b):
        """{row: what ▶ in the gutter runs}: tests, main functions and classes, HTTP requests."""
        run_rows = {}
        for i in test_rows(b):
            run_rows[i] = ('test', i)
        if b.lang in OTHER_LANGS:
            from .languages import main_line
            ml = main_line(b.text(), b.lang)
            if ml is not None:
                run_rows[ml] = 'file'
        if self.is_http_file(b):
            run_rows.update(self.http_run_rows(b))
        if b.is_java and self.intel:
            info = self.intel.file_context_lazy(b)
            for tp in info.all_types():
                m = run_entry(tp)
                if m is not None:
                    run_rows[m.line] = tp
                    if not tp.implicit:
                        run_rows.setdefault(tp.line, tp)
        return run_rows

    def _draw_blame(self, b, ty, x0, th):
        """Authors and dates of Git blame left of the gutter -> their width (0 without blame)."""
        t = self.theme
        blame = getattr(b, 'blame', None)
        if blame and getattr(b, 'blame_version', None) != b.version and len(blame) != len(b.lines):
            blame = None
        if not blame:
            return 0
        aw = min(24, max(len(x) for x in blame) + 1) if any(blame) else 0
        for r in range(th):
            li = b.top + r
            self.put(ty + r, x0, ' ' * aw, t.attr('blame', 'gutter_bg'))
            if li < len(blame):
                self.put(ty + r, x0, blame[li][:aw - 1], t.attr('blame', 'gutter_bg', 'i'))
        return aw

    def _editor_rows(self, b, th, tw, f):
        """[(line, first column, end column or None)] of the rows on the screen (folds and soft wrap)."""
        vis = editorx.visible_rows(b, b.top, th) if f.has_folds else list(range(b.top, min(len(b.lines), b.top + th)))
        rows = []
        for li in vis:
            if f.wrap:
                for c1, c2 in self.wrap_segments(b.lines[li], tw):
                    rows.append((li, c1, c2))
                    if len(rows) >= th:
                        break
            else:
                rows.append((li, 0, None))
            if len(rows) >= th:
                break
        self.screen_rows = rows
        self.vis_rows = [r[0] for r in rows] if (f.has_folds or f.wrap) else None
        return rows

    def _draw_gutter_row(self, b, li, y, x0, gw, big, ds, fe, f):
        """Breakpoint, ▶ or problem, change mark, line number and fold mark of one line."""
        t = self.theme
        if fe is not None:
            self.put(y, x0 + gw - 1, '▸', t.attr('accent', 'gutter_bg', 'b'))
            self.click.append((y, x0 + gw - 1, x0 + gw, lambda li=li: self.fold_toggle(li)))
        elif b.lang and b.lines[li].rstrip().endswith(('{', ':')) and editorx.foldable(b, li) is not None:
            self.put(y, x0 + gw - 1, '▾', t.attr('line_no', 'gutter_bg'))
            self.click.append((y, x0 + gw - 1, x0 + gw, lambda li=li: self.fold_toggle(li)))
        num = str(b.number(li) if big else li + 1).rjust(gw - 5)
        self.put(y, x0 + 3, num, t.attr('line_no_cur' if li == b.row else 'line_no', 'gutter_bg'))
        cm = self.coverage_mark(b, li)
        if cm:
            self.put(y, x0 + 2, '▌', t.attr('cov_hit' if cm == 'hit' else 'cov_miss', 'gutter_bg'))
        elif b.claude_marks and li in b.claude_marks and b.claude_marks_version == b.version:
            self.put(y, x0 + 2, '▌', t.attr('green', 'gutter_bg'))
        elif li in f.vcs:
            self.put(y, x0 + 2, '▎', t.attr('vcs_add' if f.vcs[li] == 'add' else 'vcs_mod', 'gutter_bg'))
        elif li in f.vcs_del:
            self.put(y, x0 + 2, '▔', t.attr('vcs_del', 'gutter_bg'))
        if li in f.run_rows:
            self.put(y, x0 + 1, '▶', t.attr('green', 'gutter_bg', 'b'))
            self.click.append((y, x0 + 1, x0 + 2, lambda tp=f.run_rows[li]: self.action_run() if tp == 'file' else
                               self.run_test_at(self.buf, tp[1]) if isinstance(tp, tuple) else self.run_type_from_gutter(tp)))
        elif li in f.bms:
            self.put(y, x0 + 1, f.bms[li] or '⚑', t.attr('bookmark', 'gutter_bg', 'b'))
        elif li in f.ovr:
            self.put(y, x0 + 1, f.ovr[li], t.attr('accent', 'gutter_bg', 'b'))
            self.click.append((y, x0 + 1, x0 + 2, lambda li=li, m=f.ovr[li]: (b.move_to(li, len(b.lines[li]) - len(b.lines[li].lstrip())),
                                                                              self.goto_super() if m == '↑' else self.goto_implementation())))
        elif ds:
            err = any(d.is_error for d in ds)
            self.put(y, x0 + 1, '●' if err else '▲', t.attr('red' if err else 'warning', 'gutter_bg'))
        if li in f.bps:
            state = f.dbg.bp_state.get((b.path, li)) if f.dbg else None
            pr = f.bp_props.get((b.path, li), {})
            off = f.muted or not pr.get('enabled', True)
            mark = '○' if state == 'invalid' or off else ('◉' if f.bps[li] or pr else '●')
            self.put(y, x0, mark, t.attr('dim' if off else 'bp', 'gutter_bg', 'b'))
        if li == f.exec_row:
            self.put(y, x0, '➜', t.attr('yellow', 'gutter_bg', 'b'))

    def _draw_line_extras(self, b, li, y, tx, tw, c1, last_seg, fe, hints, f):
        """After the text of a line: the end of a fold, other carets, values of the debugger, the suggestion of the assistant."""
        t = self.theme
        if fe is not None and last_seg:
            endx = tx + self.disp_col(b, li, len(b.lines[li]), hints) - b.hscroll + 1
            if f.wrap:
                endx = tx + vcol(b.lines[li], len(b.lines[li])) - vcol(b.lines[li], c1) + 1
            tail = b.lines[fe].strip()
            tail = tail if len(tail) <= 3 and tail else ''
            label = ' … %s ' % tail if tail else ' … '
            if endx < tx + tw - len(label):
                self.put(y, max(tx, endx), label, t.attr('dim', 'header_bg'))
                self.click.append((y, max(tx, endx), max(tx, endx) + len(label), lambda li=li: self.fold_toggle(li)))
        if f.extra and not f.wrap:
            line = b.lines[li]
            for a, cr, cc in f.extra:
                if a is not None and a[0] == li == cr and a[1] != cc:
                    e1, e2 = sorted((a[1], cc))
                    sx = tx + self.disp_col(b, li, e1, hints) - b.hscroll
                    seg = line[e1:e2]
                    if sx < tx + tw:
                        self.put(y, max(tx, sx), seg[max(0, tx - sx):], t.attr('fg', 'selection'))
                if cr == li:
                    cx_ = tx + self.disp_col(b, li, cc, hints) - b.hscroll
                    if tx <= cx_ < tx + tw:
                        ch = line[cc] if cc < len(line) else ' '
                        self.put(y, cx_, ch if ch != '\t' else ' ', t.attr('bg', 'fg'))
        if f.inline and f.exec_row - 40 <= li <= f.exec_row and last_seg and not f.wrap:
            self.draw_inline_values(b, li, y, tx, tw, f.inline)
        if li == b.row and last_seg and self.focus == 'editor':
            gt = self.ghost_text(b)
            if gt:
                gx = tx + self.disp_col(b, li, b.col, hints) - b.hscroll
                first, _, rest = gt.partition('\n')
                if gx < tx + tw:
                    self.put(y, gx, clip(first + ('  ⇥ +%d' % (rest.count('\n') + 1) if rest else '  ⇥'), tx + tw - gx),
                             t.attr('inlay_fg', 'bg', 'i'))

    def _draw_sticky(self, b, ty, x0, gw, tx, tw, f):
        """Sticky lines: the headers of the blocks around the first visible line -> their rows."""
        t = self.theme
        sticky = self.sticky_rows(b) if not self.findbar else []
        for i, srow in enumerate(sticky):
            y = ty + i
            self.put(y, x0, ' ' * gw, t.attr('line_no', 'sticky_bg'))
            self.put(y, x0 + 3, str(srow + 1).rjust(gw - 5), t.attr('line_no', 'sticky_bg'))
            self.put(y, tx, ' ' * tw, t.attr('fg', 'sticky_bg'))
            self.draw_text_line(b, srow, y, tx, tw, False, None, None, None, {}, line_bg='sticky_bg', hints=(), seg=None, guide=0,
                                depth0=f.depths[srow] if f.depths and srow < len(f.depths) else None, keep_hscroll=False)
            self.click.append((y, x0, tx + tw, lambda srow=srow: (self.nav_push(), b.move_to(srow, len(b.lines[srow]) - len(b.lines[srow].lstrip())),
                                                                  setattr(self, 'follow_caret', True))))
        if sticky:
            self.put(ty + len(sticky), tx, '', t.attr('fg', 'bg'))
        return sticky

    def _draw_inspection(self, b, ty, x0, w):
        """The count of errors and warnings in the corner (✓ when the analysis found none)."""
        t = self.theme
        errs = sum(1 for d in b.diags if d.is_error)
        warns = len(b.diags) - errs
        if not b.lang:
            return
        if errs or warns:
            s = ''
            if errs:
                s += ' ● %d' % errs
            if warns:
                s += ' ▲ %d' % warns
            s += ' '
            self.put(ty, x0 + w - 1 - swidth(s), s, t.attr('red' if errs else 'warning', 'bg', 'b'))
            self.click.append((ty, x0 + w - 1 - swidth(s), x0 + w - 1, lambda: self.show_bottom('Problems')))
        elif self.analyzer and not self.analyzer.running and not self.analyzer.error and b.path in self.analyzed_paths():
            self.put(ty, x0 + w - 4, ' ✓ ', t.attr('green', 'bg', 'b'))

    def _editor_cursor(self, b, rows, ty, tx, tw, sticky):
        """Where the terminal's cursor goes: the caret, when it is on the screen."""
        for r, (li, c1, c2) in enumerate(rows):
            if li != b.row:
                continue
            line = b.lines[li]
            if c2 is not None and not (c1 <= b.col < c2 or (b.col == c2 and c2 >= len(line))):
                continue
            if c2 is not None:
                cx = tx + vcol(line, b.col) - vcol(line, c1)
            else:
                cx = tx + self.disp_col(b, li, b.col) - b.hscroll
            if r >= sticky and tx <= cx < tx + tw + 1:
                return (ty + r, cx)
            break
        return None

    def analyzed_paths(self):
        return getattr(self, '_analyzed', set())

    def draw_tabs(self, y, x0, w):
        t = self.theme
        self.put(y, x0, ' ' * w, t.attr('fg', 'tab_bg'))
        if not self.buffers:
            return
        tabs = []
        for i, b in enumerate(self.buffers):
            icon, col = self.file_icon(b.path) if b.path else ('≡', 'dim')
            name = b.name + (' *' if b.modified else '')
            tabs.append((i, icon, col, name))
        widths = [swidth(n) + 7 for _, _, _, n in tabs]
        start = 0
        while sum(widths[start:self.cur + 1]) > w and start < self.cur:
            start += 1
        x = x0
        self.tab_spans = []
        for i, icon, col, name in tabs[start:]:
            tw = swidth(name) + 7
            if x + tw > x0 + w:
                self.put(y, x0 + w - 2, '»', t.attr('dim', 'tab_bg'))
                break
            active = i == self.cur
            bg = 'tab_active_bg' if active else 'tab_bg'
            errs = self.buffers[i].diags and any(d.is_error for d in self.buffers[i].diags)
            self.put(y, x, ' ' * tw, t.attr('fg', bg))
            self.put(y, x + 1, icon, t.attr(col, bg, 'b'))
            self.put(y, x + 3, name, t.attr('red' if errs else ('white' if active else 'panel_fg'), bg, 'u' if active else ''))
            self.put(y, x + tw - 3, '×', t.attr('dim', bg))
            self.click.append((y, x, x + tw - 3, lambda i=i: (self.switch_tab(i), setattr(self, 'mouse_down', ('tab', i)))))
            self.click.append((y, x + tw - 3, x + tw, lambda i=i: self.close_tab(i)))
            self.tab_spans.append((y, x, x + tw, i))
            x += tw
            self.put(y, x - 1, '│', t.attr('border', 'tab_bg'))

    def draw_empty_editor(self, y, x, h, w):
        t = self.theme
        hints = [('Search Everywhere / Go to Class', 'Ctrl+N'), ('Recent Files', 'Ctrl+E'),
                 ('Project View', 'Alt+1'), ('New Java Class', 'Alt+Insert'), ('Main Menu', 'F10'),
                 ('Run', 'Shift+F10 / F5'), ('Keymap Reference', 'Help menu')]
        yy = y + max(1, (h - len(hints) * 2) // 2)
        for label, key in hints:
            label = tr(label)
            s = '%s  %s' % (label, key)
            xx = x + max(0, (w - swidth(s)) // 2)
            self.put(yy, xx, label, t.attr('dim', 'bg'))
            self.put(yy, xx + swidth(label) + 2, key, t.attr('accent', 'bg'))
            yy += 2

    def draw_findbar(self, y, x0, w, b):
        t = self.theme
        fb = self.findbar
        bgk = 'header_bg'
        self.put(y, x0, ' ' * w, t.attr('fg', bgk))
        matches = fb.compute(b)
        cur_idx = self.current_match_index(b, matches)
        if getattr(b, 'big', False):           # the whole file is not searched at once: Enter finds the next match
            info = fb.error or ('Enter: next' if fb.find.text else '')
        else:
            info = fb.error or ('%d/%d' % (cur_idx + 1, len(matches)) if matches and cur_idx >= 0 else
                                '%d results' % len(matches) if fb.find.text else '')
        opts = '%s %s %s' % ('[Cc]' if fb.case else ' Cc ', '[W]' if fb.words else ' W ', '[.*]' if fb.regex else ' .* ')
        fw = max(10, min(40, w - 40))
        self.put(y, x0 + 1, '⌕', t.attr('dim', bgk))
        focused = self.focus == 'find'
        c1 = fb.find.draw(self, y, x0 + 3, fw, t.attr('bright', 'bg'), t.attr('white', 'selection'))
        self.put(y, x0 + 4 + fw, opts, t.attr('dim', bgk))
        self.put(y, x0 + 5 + fw + len(opts), info, t.attr('red' if (fb.find.text and not matches) else 'fg', bgk))
        hint = '↑↓/F3 next  Alt+C/W/X  Esc'
        self.put(y, x0 + w - len(hint) - 1, hint, t.attr('dim', bgk))
        cursor = (y, c1) if focused and fb.field == 0 else None
        if fb.replace:
            self.put(y + 1, x0, ' ' * w, t.attr('fg', bgk))
            self.put(y + 1, x0 + 1, '⇄', t.attr('dim', bgk))
            c2 = fb.repl.draw(self, y + 1, x0 + 3, fw, t.attr('bright', 'bg'), t.attr('white', 'selection'))
            self.put(y + 1, x0 + 4 + fw, 'Enter: Replace   Alt+A: Replace All   Tab: switch field', t.attr('dim', bgk))
            if focused and fb.field == 1:
                cursor = (y + 1, c2)
        return cursor

    def current_match_index(self, b, matches):
        s = b.sel()
        for i, (r, c1, c2) in enumerate(matches):
            if s and s[0] == (r, c1) and s[1] == (r, c2):
                return i
        return -1

    def ensure_visible(self, b, th, tw):
        while editorx.hidden_by(b, b.row) is not None:
            editorx.expand(b, b.row)
        if getattr(b, 'soft_wrap', False):
            b.hscroll = 0
            if b.row < b.top:
                b.top = b.row
                return
            segs = self.wrap_segments(b.lines[b.row], tw)
            k = next((i for i, (s0, e0) in enumerate(segs) if s0 <= b.col < e0), len(segs) - 1)
            need = k + 1
            vis = editorx.visible_rows(b, b.top, max(1, b.row - b.top + 1)) if editorx.folds(b) else range(b.top, b.row)
            counts = [len(self.wrap_segments(b.lines[r], tw)) for r in vis if r < b.row]
            need += sum(counts)
            i = 0
            while need > th and i < len(counts):
                need -= counts[i]
                i += 1
            if i:
                vis = list(vis)
                b.top = vis[i] if i < len(vis) else b.row
            return
        if b.row < b.top:
            b.top = b.row
        elif editorx.folds(b) and b.row > b.top:
            if b.row not in editorx.visible_rows(b, b.top, th):
                t, cnt = b.row, 1
                while cnt < th and t > 0:
                    t = editorx.prev_visible(b, t)
                    cnt += 1
                b.top = max(0, t)
        elif b.row >= b.top + th:
            b.top = b.row - th + 1
        vc = self.disp_col(b, b.row, b.col)
        if vc < b.hscroll:
            b.hscroll = max(0, vc - 8)
        elif vc >= b.hscroll + tw:
            b.hscroll = vc - tw + 8

    def brace_match(self, b):
        line = b.lines[b.row]
        cands = []
        if b.col < len(line) and line[b.col] in '()[]{}':
            cands.append(b.col)
        if b.col > 0 and line[b.col - 1] in '()[]{}':
            cands.append(b.col - 1)
        for c in cands:
            kind = b.hl.kind_at(b.row, c + 1)
            if kind in ('string', 'comment', 'doc'):
                continue
            ch = line[c]
            pairs = {'(': ')', '[': ']', '{': '}'}
            if ch in pairs:
                other = self._scan(b, b.row, c, ch, pairs[ch], 1)
            else:
                opener = {v: k for k, v in pairs.items()}[ch]
                other = self._scan(b, b.row, c, ch, opener, -1)
            return {(b.row, c): bool(other), **({other: True} if other else {})}
        return {}

    def _scan(self, b, row, col, ch, target, d):
        depth = 0
        r = row
        limit = 3000
        first = True
        while 0 <= r < len(b.lines) and limit > 0:
            limit -= 1
            toks = [tk for tk in b.hl.tokens(r) if tk[2] == 'op']
            if d < 0:
                toks = reversed(toks)
            for s, e, k in toks:
                if first and ((d > 0 and s < col) or (d < 0 and s > col)):
                    continue
                c = b.lines[r][s]
                if c == ch:
                    depth += 1
                elif c == target:
                    depth -= 1
                    if depth == 0:
                        return (r, s)
            first = False
            r += d
        return None

    def usage_overlays(self, b):
        """(faded spans by row, occurrence spans by row, occurrence rows) for the editor."""
        from .usages import unused_spans, occurrences
        fades = {}
        if b.lang and len(b.lines) < 20000:
            counts, diags = self.usage_counts, b.diags

            def unused(s):
                res = {}
                for r, s0, e0 in unused_spans(s, counts, diags):
                    res.setdefault(r, []).append((s0, e0, s.lines[r][s0:e0] if r < len(s.lines) else ''))
                return res
            found = self.overlay(b, 'unused', (b.version, id(counts), id(diags), len(diags)), unused, {})
            for r in range(b.top, min(len(b.lines), b.top + self.H)):
                for s0, e0, text in found.get(r, ()):
                    if b.lines[r][s0:e0] == text:         # the line may have been edited since
                        fades.setdefault(r, []).append((s0, e0))
        usage_rows, occ = {}, []
        name = self.caret_symbol(b)
        if name and b.sel() is None:
            key = (b.uid, b.version, name)
            if self._occ_cache and self._occ_cache[0] == key:
                occ = self._occ_cache[1]
            else:
                occ = occurrences(b, name) if len(b.lines) < 20000 else []
                self._occ_cache = (key, occ)
            if len(occ) > 1:
                for r, s0, e0 in occ:
                    usage_rows.setdefault(r, []).append((s0, e0))
            else:
                occ = []
        return fades, usage_rows, occ

    def caret_symbol(self, b):
        from .usages import IDENT_KINDS
        if not b or not b.lang or self.focus not in ('editor', 'find'):
            return None
        line = b.lines[b.row]
        for s0, e0, k in b.hl.tokens(b.row):
            if s0 <= b.col <= e0 and k in IDENT_KINDS:
                return line[s0:e0]
        return None

    def draw_text_line(self, b, li, y, x, w, is_cur, sel, matches, diags, braces, line_bg=None, fades=None, usages=None,
                       hints=(), seg=None, guide=0, depth0=None, keep_hscroll=True, typos=()):
        t = self.theme
        line = b.lines[li]
        n = len(line)
        base_bg = line_bg or ('cur_line' if is_cur and not sel and self.focus == 'editor' else 'bg')
        fg = ['fg'] * (n + 1)
        fl = [''] * (n + 1)
        bg = [base_bg] * (n + 1)
        toks = b.hl.tokens(li)
        for s, e, k in toks:
            st = TOKSTYLE.get(k, ('fg', ''))
            f, f2 = st
            if k in ('comment', 'doc') and ('TODO' in line[s:e] or 'FIXME' in line[s:e]):
                f, f2 = 'todo', 'i'
            for i in range(s, min(e, n)):
                fg[i] = f
                fl[i] = f2
        for s0, e0, (sf, sfl) in self.semantic_spans(b, li):
            for i in range(max(0, s0), min(e0, n)):
                fg[i] = sf
                fl[i] = sfl
        if depth0 is not None:
            d = depth0
            rb = ('rb1', 'rb2', 'rb3')
            for s, e, k in toks:
                if k == 'op' and s < n:
                    ch = line[s]
                    if ch in '([{':
                        fg[s] = rb[d % 3]
                        d += 1
                    elif ch in ')]}':
                        d = max(0, d - 1)
                        fg[s] = rb[d % 3]
        if fades:
            for s0, e0 in fades:
                for i in range(max(0, s0), min(e0, n)):
                    fl[i] += 'f'
        if usages:
            for s0, e0 in usages:
                for i in range(s0, min(e0, n)):
                    bg[i] = 'usage_bg'
        for s0, e0 in typos or ():                      # misspelled words: underlined
            for i in range(max(0, s0), min(e0, n)):
                fl[i] += 'u'
        if matches:
            for r, c1, c2 in matches:
                for i in range(c1, min(c2, n)):
                    bg[i] = 'search_bg'
        if sel:
            (r1, c1), (r2, c2) = sel
            if r1 <= li <= r2:
                a = c1 if li == r1 else 0
                e = c2 if li == r2 else n + 1
                for i in range(a, min(e, n + 1)):
                    bg[i] = 'selection'
        if diags:
            for d in diags:
                if not d.is_error and (d.code == 'unnecessary' or UNUSED_DIAG.search(d.message)):
                    continue        # shown faded instead of a yellow warning
                a = min(d.col, n)
                e = min(max(a + 1, d.col + d.length), n + 1)
                for i in range(a, e):
                    if d.is_error:
                        fg[i] = 'error'
                        fl[i] = 'w'
                    else:
                        bg[i] = 'warning_bg' if bg[i] in ('bg', 'cur_line') else bg[i]
                        fl[i] = 'u'
        for (r, c), ok in braces.items():
            if r == li and c < n:
                bg[c] = 'brace_bg' if ok else 'error_bg'
                fl[c] = 'b'
        c_from, c_to = (seg[0], seg[1]) if seg else (0, n)
        left = vcol(line, c_from) if seg else (b.hscroll if keep_hscroll else 0)
        v = 0
        sx_end = x + w
        run_text, run_attr, run_x = [], None, None
        hint_at = {}
        for hc, text, kind in hints or ():
            hint_at.setdefault(min(hc, n), []).append(text)
        hint_attr = t.attr('inlay_fg', 'inlay_bg', 'i')
        plain = line.isascii() or bool(narrow(line.replace('\t', ' ')))     # each character one cell (tabs aside)

        def flush():
            if run_text:
                self.put(y, run_x, ''.join(run_text), run_attr)

        def put_hint(text, v):
            sx = x + v - left
            hw = swidth(text)
            if sx + hw <= x or sx >= sx_end:
                return
            if sx < x:
                text = text[x - sx:]
                sx = x
            self.put(y, sx, clip(text, sx_end - sx), hint_attr)
        for i in range(n):
            if hint_at and i in hint_at:
                flush()
                run_text, run_attr, run_x = [], None, None
                for text in hint_at[i]:
                    put_hint(text, v)
                    v += swidth(text)
            ch = line[i]
            wdt = TAB - v % TAB if ch == '\t' else 1 if plain else cw(ch)
            if i >= c_to:
                break
            if v + wdt <= left or i < c_from:
                v += wdt
                continue
            sx = x + v - left
            if sx >= sx_end:
                break
            disp, dw = (' ' * wdt if ch == '\t' else ch), wdt
            if sx < x:
                disp, dw, sx = ' ' * (sx + wdt - x), sx + wdt - x, x
            if sx + dw > sx_end:
                disp = ' ' * (sx_end - sx)
            a = t.attr(fg[i], bg[i], fl[i])
            if a != run_attr or run_x is None:
                flush()
                run_text, run_attr, run_x = [disp], a, sx
            else:
                run_text.append(disp)
            v += wdt
        flush()
        if hint_at and n in hint_at and c_to >= n:
            for text in hint_at[n]:
                put_hint(text, v)
                v += swidth(text)
        if seg:
            v = vcol(line, min(c_to, n)) + (0 if c_to < n else 0)
        endx = x + max(0, v - left)
        if guide and not seg or (guide and seg and c_from == 0):
            lead = self.guide_level(b, li)
            k = guide
            while k < lead:
                gx = x + k - left
                if x <= gx < sx_end:
                    ci = col_from_vcol(line, k)
                    if ci >= n or line[ci] in ' \t':
                        gbg = bg[min(ci, n)] if ci <= n else base_bg
                        if gbg != 'selection':
                            self.put(y, gx, '│', t.attr('indent_guide', gbg))
                k += guide
        if endx < sx_end:
            eol_bg = bg[n] if c_to >= n else base_bg
            if eol_bg == 'selection':
                self.put(y, endx, ' ', t.attr('fg', 'selection'))
                endx += 1
            if base_bg in ('cur_line', 'exec_bg', 'bp_bg', 'sticky_bg') and endx < sx_end:
                self.put(y, endx, ' ' * (sx_end - endx), t.attr('fg', base_bg))
            if c_to >= n and (diags and n == 0 or (diags and any(d.col >= n for d in diags) and endx < sx_end)):
                if any(d.is_error and d.col >= n for d in diags):
                    self.put(y, max(x, endx), ' ', t.attr('fg', 'error_bg'))

    def draw_inline_values(self, b, li, y, x, w, values):
        """IntelliJ-style variable values after the code while debugging."""
        line = b.lines[li]
        names = []
        for s0, e0, k in b.hl.tokens(li):
            if k in ('ident', 'self', 'field', 'constant'):
                nm = line[s0:e0]
                if nm in values and nm not in names:
                    names.append(nm)
        if not names:
            return
        text = '   ' + ', '.join('%s: %s' % (nm, values[nm]) for nm in names[:4])
        end = vcol(line, len(line.rstrip())) - b.hscroll
        if end < 0 or end + 4 >= w:
            return
        self.put(y, x + end, clip(text, w - end), self.theme.attr('inline_val', 'exec_bg' if self.debug and self.debug.location == (b.path, li) else 'bg', 'i'))

    def draw_scrollbar(self, b, y, x, h, occ=()):
        t = self.theme
        n = len(b.lines)
        for r in range(h):
            self.put(y + r, x, ' ', t.attr('dim', 'bg'))
            self.click.append((y + r, x, x + 1, lambda r=r: self._scrollbar_jump(b, r, h)))
        if n > h:
            th = max(1, h * h // n)
            top = (h - th) * b.top // max(1, n - h)
            for r in range(th):
                self.put(y + top + r, x, '▐', t.attr('border', 'bg'))
        n_lines = max(n, 1)

        def row_of(r):
            return r * h // n_lines if n_lines > h else r
        vcs, vcs_del = self.vcs_marks(b) if getattr(self, 'git', None) else ({}, set())
        for r, kind in vcs.items():
            yy = row_of(r)
            if 0 <= yy < h:
                self.put(y + yy, x, '▕', t.attr('vcs_add' if kind == 'add' else 'vcs_mod', 'bg'))
        if self.findbar:
            for r, c1, c2 in self.findbar.compute(b)[:5000]:
                yy = row_of(r)
                if 0 <= yy < h:
                    self.put(y + yy, x, '▬', t.attr('search_bg', 'bg'))
        for r in self._bm().get(b.path, {}) if b.path else ():
            yy = row_of(r)
            if 0 <= yy < h:
                self.put(y + yy, x, '◆', t.attr('bookmark', 'bg'))
        for r, _, _ in occ or ():
            yy = row_of(r)
            if 0 <= yy < h:
                self.put(y + yy, x, '▬', t.attr('usage_mark', 'bg'))
        marks = {}
        for d in b.diags:
            yy = row_of(d.row)
            if 0 <= yy < h:
                marks[yy] = marks.get(yy) or d.is_error
        for yy, err in marks.items():
            self.put(y + yy, x, '▬', t.attr('red' if err else 'warning', 'bg'))

    def _scrollbar_jump(self, b, r, h):
        n = len(b.lines)
        row = min(n - 1, r * n // max(1, h)) if n > h else min(n - 1, r)
        self.nav_push()
        b.move_to(row, 0)
        b.top = max(0, row - h // 2)
        self.follow_caret = True

    # ---------------------------------------------------------- bottom panel
    def draw_bottom(self):
        t = self.theme
        y0, x0, h, w = self.r_bottom
        focused = self.focus == 'bottom'
        bgk = 'panel_bg'
        for r in range(h):
            self.put(y0 + r, x0, ' ' * w, t.attr('fg', bgk))
        self.put(y0, x0, '─' * w, t.attr('border', 'header_bg' if focused else bgk))
        self.put(y0, x0, ' ' * w, t.attr('fg', 'header_bg' if focused else bgk))
        x = x0 + 1
        for name in self.visible_bottom_tabs():
            icon = BOTTOM_ICONS.get(name) or assistant_icon(name) or getattr(self, 'plugin_windows', {}).get(name, ('▣',))[0]
            label = ' %s %s ' % (icon, tr(name))
            cnt = ''
            if name == 'Problems':
                e = sum(1 for ds in self.diagnostics.values() for d in ds if d.is_error)
                cnt = ' %d' % e if e else ''
            if name == 'Run' and self.run_session and self.run_session.alive:
                label = ' ▶ Run● '
            active = name == self.bottom_tab
            a = t.attr('white' if active else 'panel_fg', 'tab_active_bg' if active else ('header_bg' if focused else bgk), 'b' if active else '')
            self.put(y0, x, label + cnt, a)
            self.click.append((y0, x, x + swidth(label + cnt), lambda n=name: self.show_bottom(n, focus=True)))
            x += swidth(label + cnt) + 1
        btns = []
        if self.bottom_tab == 'Run':
            btns = []
            tabs = getattr(self, 'run_tabs', [])
            if len(tabs) > 1:
                for i, (nm, sess, con) in enumerate(tabs):
                    mark = '●' if sess.alive else '○'
                    cur = '▸' if sess is self.run_session else ' '
                    btns.append(('%s%s %s ' % (cur, mark, clip(nm, 14)), lambda i=i: self.switch_run_tab(i)))
            btns += [(' ⟳ Rerun ', self.action_rerun), (' ■ Stop ', self.action_stop), (' ⌫ Clear ', self.run_console.clear)]
        elif self.bottom_tab == 'Debug':
            s = self.debug
            if s and s.active:
                btns = [(' ▶ F9 ', lambda: self.debug_command('resume')), (' ⤼ F8 ', lambda: self.debug_command('over')),
                        (' ↓ F7 ', lambda: self.debug_command('into')), (' ↑ ⇧F8 ', lambda: self.debug_command('out')),
                        (' ⇥ ⌥F9 ', lambda: self.debug_command('cursor')), (' ⧗ ⌥F8 ', self.evaluate_dialog),
                        (' ‖ ', lambda: self.debug_command('pause')), (' ■ ', self.action_stop)]
            else:
                btns = [(' ✱ Debug ⇧F9 ', self.action_debug), (' Breakpoints ', self.view_breakpoints)]
        elif self.bottom_tab == 'Git':
            btns = [(' ✓ Commit ', self.git_commit_dialog), (' ↑ Push ', self.git_push), (' ↓ Pull ', self.git_pull),
                    (' ⎇ Branches ', self.git_branches), (' ⟳ ', self.git_refresh)]
        elif self.bottom_tab in AI_TABS:
            ch = self.claude_chat()
            from .claude import MODE_LABEL
            btns = [(' Mode: %s ' % MODE_LABEL[ch.mode], self.cycle_claude_mode),
                    (' ⟲ Sessions ', self.claude_sessions_popup), (' ＋ New ', ch.new_chat),
                    (' ↗ Full screen ', lambda: self.claude_fullscreen(ch.session_id))]
            if ch.busy:
                btns.append((' ■ Stop ', ch.stop))
            if x + sum(swidth(trm(s)) for s, _ in btns) + 5 > x0 + w:      # no room: only the icons
                btns = [(' %s ' % (MODE_LABEL[ch.mode] if 'Mode' in s else s.split()[0]), cb) for s, cb in btns]
        btns.append((' — ', self.hide_bottom))
        btns = [(trm(s_), cb) for s_, cb in btns]
        bx = x0 + w - sum(swidth(s) for s, _ in btns) - 1
        for s, cb in btns:
            if bx > x:
                self.put(y0, bx, s, t.attr('dim', 'header_bg' if focused else bgk))
                self.click.append((y0, bx, bx + swidth(s), cb))
            bx += swidth(s)
        return self.draw_tab_body(self.bottom_tab, (y0 + 1, x0, h - 1, w))

    def draw_tab_body(self, tab, body):
        """The inside of a tool window (also in a window of its own, see views.py) -> where the cursor goes, or None."""
        t = self.theme
        if tab == 'Run':
            return self.draw_console(body)
        if tab == 'Terminal':
            return self.draw_terminal(body)
        if tab in AI_TABS:
            return self.draw_claude(body)
        if tab == 'Debug':
            return self.draw_debug(body)
        if tab == 'Karel':
            return self.draw_karel(body)
        if tab == 'Build' and getattr(self, 'build_tool_view', False) and getattr(self, 'build_console', None):
            return self.draw_console(body, self.build_console, alive=False)
        if tab == 'Tests' and getattr(self, 'show_test_output', False) and getattr(self, 'test_console', None):
            return self.draw_console(body, self.test_console, alive=False)
        if tab == 'HTTP':
            if self.http_console is None:
                self.put(body[0] + 1, body[1] + 2, trm('Open a .http file and press ▶ in the gutter (or F5) to send a request.'),
                         t.attr('dim', 'panel_bg', 'i'))
                return None
            return self.draw_console(body, self.http_console, alive=False)
        if tab == 'Database' and not self.lists.get('Database'):
            self.db_refresh()
        if tab == 'Containers' and not self.lists.get('Containers'):
            self.cw_refresh()
        if tab in getattr(self, 'plugin_windows', {}):
            try:
                lines = self.plugin_windows[tab][1]() or []
            except Exception as e:  # noqa: BLE001
                lines = ['Plugin error: %s' % e]
            self.lists[tab] = [([(str(l), 'fg', '')], None) for l in lines]
            self.list_sel.setdefault(tab, 0)
            self.list_top.setdefault(tab, 0)
        self.draw_list(tab, body)
        return None

    def draw_console(self, rect, console=None, alive=None):
        t = self.theme
        y0, x0, h, w = rect
        lines = (console or self.run_console).snapshot()
        if alive is None:
            alive = self.run_session and self.run_session.alive
        if not lines and not alive:
            self.put(y0 + 1, x0 + 2, tr('Nothing is running. Press Shift+F10 / F5 to run the current file.'), t.attr('dim', 'panel_bg', 'i'))
            return None
        # wrap lines, walking back from the end only as far as the viewport needs
        need = h + self.run_scroll + 1
        room = max(1, w - 2)

        def wrap(segs):
            skip = sum(len(text) for _, text in segs) - need * room
            skip = skip // room * room if skip > 3 * need * room else 0        # a huge line: only its last rows
            out, cur, used = [], [], 0
            for kind, text in segs:
                i = min(skip, len(text))
                skip -= i
                while i < len(text):
                    if used >= room:
                        out.append(cur)
                        cur, used = [], 0
                    part = clip(text[i:i + room], room - used)
                    if not part:                                   # a wide character does not fit
                        if used:
                            used = room
                            continue
                        part = text[i]
                    cur.append((kind, part))
                    used += swidth(part)
                    i += len(part)
            out.append(cur)
            return out
        rows = []
        tail = []
        if alive:
            if lines and self.run_console.partial:
                lines = lines[:-1] + [lines[-1] + [('in', self.run_input)]]
            else:
                tail = [[('in', self.run_input)]]
        for li in range(len(lines) - 1, -1, -1):
            rows[:0] = [(li, r) for r in wrap(lines[li])]
            if len(rows) >= need:
                break
        rows += [(len(lines), r) for r in tail]
        if self.run_scroll and len(rows) < h + self.run_scroll:
            self.run_scroll = max(0, len(rows) - h)
        maxscroll = max(0, len(rows) - h)
        self.run_scroll = max(0, min(self.run_scroll, maxscroll))
        start = max(0, len(rows) - h - self.run_scroll)
        colors = {'out': 'fg', 'err': 'red', 'sys': 'dim', 'in': 'stdin'}
        cursor = None
        for i in range(h):
            idx = start + i
            if idx >= len(rows):
                break
            li, segs = rows[idx]
            x = x0 + 1
            text_all = ''.join(s[1] for s in segs)
            link = LINK_RE.search(text_all)
            for kind, text in segs:
                flags = 'u' if link and kind in ('err', 'out') and LINK_RE.search(text) else ''
                col = colors.get(kind, 'fg')
                if flags:
                    col = 'link'
                self.put(y0 + i, x, text, t.attr(col, 'panel_bg', flags))
                x += swidth(text)
            if link:
                self.click.append((y0 + i, x0, x0 + w, lambda m=link: self.open_link(m)))
            if idx == len(rows) - 1 and alive and self.focus == 'bottom':
                back = swidth(self.run_input[getattr(self, 'run_input_pos', len(self.run_input)):])
                cursor = (y0 + i, max(x0, min(x - back, x0 + w - 1)))
        if self.run_scroll:
            self.put(y0, x0 + w - 18, ' ↓ %d more lines ' % self.run_scroll, t.attr('yellow', 'panel_bg'))
        return cursor

    def draw_karel(self, rect):
        t = self.theme
        y0, x0, h, w = rect
        bg = 'panel_bg'
        frames = getattr(self, 'karel_frames', [])
        if not frames:
            for i, l in enumerate(['Run a Karel program inside the IDE: Run > Run Karel in IDE (Ctrl+Alt+K) or Enter here.',
                                   'Every command is recorded: ←/→ step through the run, Space plays it, +/- change the speed,',
                                   'Home/End jump, g shows the goal world. Breakpoints still work (the program pauses there).']):
                self.put(y0 + 1 + i, x0 + 2, clip(l, w - 4), t.attr('dim', bg, 'i'))
            return None
        pos = max(0, min(getattr(self, 'karel_pos', 0), len(frames) - 1))
        cmd, text = frames[pos]
        if getattr(self, 'karel_show_goal', False) and getattr(self, 'karel_goal', ''):
            text, cmd = self.karel_goal, 'goal'
        rows = [r for r in text.strip('\n').split('\n') if not r.startswith('karel on')]
        under = next((r for r in text.split('\n') if r.startswith('karel on')), '')
        cell_w = 2 if max((len(r) for r in rows), default=0) * 2 + 4 <= w - 34 else 1
        arrows = {'>': '▶', '^': '▲', '<': '◀', 'v': '▼', 'E': '▶', 'N': '▲', 'W': '◀', 'S': '▼'}
        for ry, row in enumerate(rows[:h - 1]):
            x = x0 + 2
            for ch in row:
                if ch == '#':
                    s, a = '█' * cell_w, t.attr('border', bg)
                elif ch == '.':
                    s, a = ('· ' if cell_w == 2 else '·'), t.attr('dim', 'bg')
                elif ch == '*' or ch.isdigit():
                    n = '1' if ch == '*' else ch
                    s, a = (('● ' if n == '1' else '●' + n) if cell_w == 2 else '●'), t.attr('yellow', 'bg', 'b')
                elif ch in arrows:
                    s = arrows[ch] + (' ' if cell_w == 2 else '')
                    a = t.attr('green', 'diff_add_bg' if ch in 'ENWS' else 'bg', 'b')
                else:
                    s, a = ch * cell_w, t.attr('fg', 'bg')
                self.put(y0 + ry, x, s, a)
                x += cell_w
        ix = x0 + 4 + max((len(r) for r in rows), default=0) * cell_w
        info = ['Karel  %s' % getattr(self, 'karel_world_name', ''),
                'Step %d / %d' % (pos + 1, len(frames)), 'Command: %s' % cmd, under,
                '▶ playing' if getattr(self, 'karel_playing', False) else '‖ paused (Space plays)',
                '← → step · Home/End · +/- speed · g goal']
        for i, l in enumerate(info):
            if l:
                self.put(y0 + i, ix, clip(l, x0 + w - ix - 1), t.attr('bright' if i < 2 else 'dim', bg, 'b' if i == 0 else ''))
        # progress bar
        bw = max(10, x0 + w - ix - 2)
        filled = int(bw * (pos + 1) / len(frames))
        self.put(y0 + len(info) + 1, ix, '━' * filled, t.attr('accent', bg))
        self.put(y0 + len(info) + 1, ix + filled, '─' * (bw - filled), t.attr('border', bg))
        return None

    def draw_debug(self, rect):
        t = self.theme
        y0, x0, h, w = rect
        s = self.debug
        bg = 'panel_bg'
        if s is None:
            lines = ['Start debugging with Shift+F9 (or the ✱ Debug button). Works for Java, C, C++ and Python.',
                     'Breakpoints: Ctrl+F8 or click in the gutter left of the line numbers; Run > Breakpoint Condition for conditions.',
                     'While paused: F8 step over · F7 step into · Shift+F8 step out · F9 resume · Alt+F9 run to cursor · Alt+F8 evaluate.',
                     'Variables show up here and next to the code; Tab switches Frames / Variables / Console.']
            for i, l in enumerate(lines):
                self.put(y0 + 1 + i, x0 + 2, clip(l, w - 4), t.attr('dim', bg, 'i'))
            return None
        state = {'starting': '… starting', 'running': '▶ Running', 'suspended': '⏸ Paused', 'terminated': '■ Finished'}[s.state]
        info = state
        if s.suspended and s.location:
            info += ' at %s:%d' % (os.path.basename(s.location[0]), s.location[1] + 1)
            if s.reason:
                info += ' (%s)' % s.reason
        if s.desc and s.suspended:
            info += ' — ' + trm(s.desc)
        if s.active and s.reversible:
            info = '⏺ ' + info
        col = 'red' if s.reason == 'exception' and s.suspended else ('yellow' if s.suspended else 'green' if s.state == 'running' else 'dim')
        self.put(y0, x0 + 1, clip(info, w - 30), t.attr(col, bg, 'b'))
        panes = [('frames', 'Frames'), ('vars', 'Variables'), ('console', 'Console')]
        px = x0 + w - 2 - sum(len(n) + 3 for _, n in panes)
        panes = [(k_, tr(n_)) for k_, n_ in panes]
        for key, name in panes:
            a = t.attr('white', 'tab_active_bg', 'b') if s.pane == key else t.attr('dim', bg)
            self.put(y0, px, ' %s ' % name, a)
            self.click.append((y0, px, px + len(name) + 2, lambda k=key: (setattr(s, 'pane', k), self.set_focus('bottom'))))
            px += len(name) + 3
        body_y, body_h = y0 + 1, h - 1
        if self.draw_debug_tabs(body_y, x0, w):     # several programs are debugged
            body_y, body_h = body_y + 1, body_h - 1
        focused = self.focus == 'bottom'
        if s.pane == 'console':
            return self.draw_console((body_y, x0, body_h, w))
        fw = max(24, min(w // 3, 60))
        # frames
        self.put(body_y, x0 + 1, 'Frames' + ('' if s.frames else '  (program is running)' if s.state == 'running' else ''), t.attr('bright', bg, 'b'))
        for i in range(body_h - 1):
            idx = s.top['frames'] + i
            if idx >= len(s.frames):
                break
            f = s.frames[idx]
            sel = idx == s.sel['frames'] and s.pane == 'frames'
            rbg = ('panel_sel' if focused else 'panel_sel_inactive') if sel else bg
            mark = '▶ ' if idx == s.frame_idx else '  '
            a = t.attr('white' if sel else ('fg' if f.path else 'dim'), rbg)
            self.put(body_y + 1 + i, x0, ' ' * fw, a)
            self.put(body_y + 1 + i, x0 + 1, clip(mark + f.name, fw - 2), a)
            self.click.append((body_y + 1 + i, x0, x0 + fw, lambda idx=idx: (setattr(s, 'pane', 'frames'), s.sel.__setitem__('frames', idx),
                                                                             self.set_focus('bottom'), self.debug_key('Enter'))))
        for r in range(body_h):
            self.put(body_y + r, x0 + fw, '│', t.attr('border', bg))
        # variables
        vx, vw = x0 + fw + 1, w - fw - 2
        rows = s.flat_vars()
        self.put(body_y, vx + 1, 'Variables' + ('  ⧗ Alt+F8 adds watches' if not s.watches else ''), t.attr('bright', bg, 'b'))
        vh = body_h - 1
        sel_i = s.sel['vars'] = max(0, min(s.sel['vars'], len(rows) - 1))
        if sel_i < s.top['vars']:
            s.top['vars'] = sel_i
        if sel_i >= s.top['vars'] + vh:
            s.top['vars'] = sel_i - vh + 1
        for i in range(vh):
            idx = s.top['vars'] + i
            if idx >= len(rows):
                break
            v = rows[idx]
            y = body_y + 1 + i
            sel = idx == sel_i and s.pane == 'vars'
            rbg = ('panel_sel' if focused else 'panel_sel_inactive') if sel else bg
            self.put(y, vx, ' ' * vw, t.attr('fg', rbg))
            x = vx + 1 + v.depth * 2
            arrow = ('▾ ' if v.expanded else '▸ ') if v.has_children else '  '
            self.put(y, x, arrow, t.attr('dim', rbg))
            x += 2
            if v in s.watch_vals:
                self.put(y, x, '⧗ ', t.attr('accent', rbg))
                x += 2
            self.put(y, x, v.name, t.attr('white' if sel else 'constant', rbg))
            x += swidth(v.name)
            self.put(y, x, ' = ', t.attr('dim', rbg))
            x += 3
            val = v.value
            vc = 'red' if v.error else 'string' if val.startswith(('"', "'")) else 'number' if val[:1].isdigit() or val[:1] == '-' and val[1:2].isdigit() else 'fg'
            room = vx + vw - x - 1
            tail = '  ' + v.type if v.type and not v.error else ''
            self.put(y, x, clip(val, room), t.attr('white' if sel else vc, rbg))
            used = swidth(clip(val, room))
            if tail and used + swidth(tail) < room:
                self.put(y, x + used, tail, t.attr('dim', rbg))
            self.click.append((y, vx, vx + vw, lambda idx=idx: (setattr(s, 'pane', 'vars'), s.sel.__setitem__('vars', idx),
                                                                 self.set_focus('bottom'), self.debug_key('Enter'))))
        if not rows:
            msg = 'Variables appear when the program stops at a breakpoint' if s.state != 'terminated' else 'The program has finished'
            self.put(body_y + 2, vx + 2, clip(msg, vw - 3), t.attr('dim', bg, 'i'))
        return None

    def draw_claude(self, rect):
        from .claude import wrap_markdown
        t = self.theme
        y0, x0, h, w = rect
        ch = self.claude_chat()
        styles = {'accent_b': t.attr('accent', 'panel_bg', 'b'), 'bright': t.attr('bright', 'panel_bg'),
                  'dim': t.attr('dim', 'panel_bg'), 'red': t.attr('red', 'panel_bg'), 'yellow': t.attr('yellow', 'panel_bg'),
                  'code': t.attr('fg', 'bg'), 'inline_code': t.attr('method_decl', 'panel_bg'),
                  'bold': t.attr('bright', 'panel_bg', 'b'), 'heading': t.attr('method_decl', 'panel_bg', 'b'),
                  'fg': t.attr('fg', 'panel_bg')}
        entries = ch.snapshot()
        rows = wrap_markdown(entries, w - 2) if entries else []
        if not entries:
            intro = [ch.about,
                     'The open file, caret, selection and compiler errors are sent along with your question.',
                     'Code mode (default): Claude writes and edits project files live, compiles and runs Java.',
                     'Tab switches Ask (read-only) → Code → Full (any shell command, web). Ctrl+Z in a file undoes Claude\'s edit.',
                     'Alt+Enter on an error → "Ask Claude"; Alt+Shift+A opens full-screen Claude Code.',
                     '' if ch.find() else ch.install_short]
            rows = [[(' ' + (self.ai(s) if 0 < i < 5 else s), 'dim' if i < 5 else 'red')] for i, s in enumerate(intro) if s]
        body_h = h - 2
        maxscroll = max(0, len(rows) - body_h)
        ch.scroll = max(0, min(ch.scroll, maxscroll))
        start = max(0, len(rows) - body_h - ch.scroll)
        for i in range(body_h):
            idx = start + i
            if idx >= len(rows):
                break
            x = x0 + 1
            for text, st in rows[idx]:
                a = styles.get(st, styles['fg'])
                if st == 'code':
                    self.put(y0 + i, x0 + 1, ' ' * (w - 3), a)
                self.put(y0 + i, x, text, a, w=x0 + w - 1 - x)
                x += swidth(text)
        if ch.scroll:
            self.put(y0, x0 + w - 18, ' ↓ %d more lines ' % ch.scroll, t.attr('yellow', 'panel_bg'))
        # input line
        iy = y0 + h - 1
        self.put(iy - 1, x0, '─' * w, t.attr('border', 'panel_bg'))
        focused = self.focus == 'bottom'
        if ch.busy:
            prompt = ' %s %s is answering…  Ctrl+C stops ' % ('⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'[self.spinner % 10], ch.name)
            self.put(iy, x0, prompt, t.attr('accent', 'panel_bg'))
            return None
        label = ' ✦ %s › ' % ch.mode.capitalize()
        self.put(iy, x0, label, t.attr('accent', 'panel_bg', 'b'))
        ix = x0 + swidth(label)
        avail = x0 + w - 1 - ix
        if ch.input:
            pos = max(0, min(getattr(ch, 'input_pos', len(ch.input)), len(ch.input)))
            before = ch.input[:pos].replace('\n', ' ⏎ ')
            after = ch.input[pos:].replace('\n', ' ⏎ ')
            # keep the caret visible: show the text around it
            while swidth(before) > avail - 1:
                before = before[1:]
            shown = clip(before + after, avail)
            self.put(iy, ix, shown, t.attr('bright', 'panel_bg'))
            return (iy, ix + swidth(before)) if focused else None
        ctx = self.claude_context_label()
        verb = 'Ask about your code' if ch.mode == 'ask' else 'Tell %s what to code or change' % ch.name
        hint = '%s%s · Enter send · Tab mode · wheel/PgUp/PgDn scroll' % (verb, ' (' + ctx + ')' if ctx else '')
        self.put(iy, ix, clip(hint, avail), t.attr('dim', 'panel_bg', 'i'))
        return (iy, ix) if focused else None

    def draw_terminal(self, rect):
        t = self.theme
        y0, x0, h, w = rect
        if self.terminal is None:
            from .terminal import TerminalSession
            self.terminal = TerminalSession(self, self.project.root)
            try:
                self.terminal.start(max(10, w - 2), max(3, h))
            except OSError as e:
                self.put(y0, x0 + 1, 'Cannot start shell: %s' % e, t.attr('red', 'panel_bg'))
                return None
        if self.draw_terminal_tabs(y0, x0, w):
            y0, h = y0 + 1, h - 1
        return self.draw_session(self.terminal, y0, x0, h, w, self.focus == 'bottom')

    def draw_session(self, term, y0, x0, h, w, focused, bg='panel_bg'):
        """The screen of a program in a terminal of the IDE (the Terminal window, or an assistant in full screen)."""
        t = self.theme
        term.resize(max(10, w - 2), max(3, h))
        with term.lock:
            emu = term.emu
            cy, cx = emu.cy, emu.cx
            show_cursor = emu.cursor_visible
            total = len(emu.lines)
            if emu.alt is not None:
                term.scroll = 0
            term.scroll = max(0, min(term.scroll, max(0, total - h)))
            start = max(0, total - h - term.scroll)
            lines = [list(l) for l in emu.lines[start:start + h]]
        cursor = None
        for i in range(h):
            idx = start + i
            if idx >= total:
                break
            x = x0 + 1
            line = lines[i]
            j = 0
            while j < len(line) and x < x0 + w - 1:
                style = line[j][1]
                k = j
                text = []
                while k < len(line) and line[k][1] == style:
                    text.append(line[k][0])
                    k += 1
                s_ = ''.join(text)
                if style:
                    fgc, bgc, fl = style
                    a = t.attr(fgc or 'fg', bgc or bg, fl)
                else:
                    a = t.attr('fg', bg)
                self.put(y0 + i, x, s_, a, w=x0 + w - 1 - x)
                x += swidth(s_)
                j = k
            if idx == cy and focused and term.scroll == 0 and show_cursor:
                cursor = (y0 + i, min(x0 + 1 + cx, x0 + w - 1))
        if term.scroll:
            self.put(y0, x0 + w - 18, ' ↑ %d lines up ' % term.scroll, t.attr('yellow', bg))
        return cursor

    def draw_list(self, tab, rect):
        t = self.theme
        y0, x0, h, w = rect
        items = self.lists.get(tab, [])
        if tab == 'Find' and self.find_title:
            self.put(y0, x0 + 1, clip(self.find_title, w - 2), t.attr('bright', 'panel_bg', 'b'))
            y0 += 1
            h -= 1
        if not items:
            msg = {'Problems': 'No problems found' + (' (analysis running…)' if self.analyzer and self.analyzer.running else ''),
                   'Build': 'Build output will appear here (Ctrl+F9 to build).',
                   'Find': 'Use Alt+F7 (Find Usages) or Alt+Shift+F (Find in Files).',
                   'TODO': 'No TODO items found.'}.get(tab, '')
            self.put(y0 + 1, x0 + 2, trm(msg), t.attr('dim', 'panel_bg', 'i'))
            return
        sel = self.list_sel[tab] = max(0, min(self.list_sel[tab], len(items) - 1))
        top = self.list_top[tab]
        if sel < top:
            top = sel
        if sel >= top + h:
            top = sel - h + 1
        self.list_top[tab] = top
        focused = self.focus == 'bottom'
        for i in range(h):
            idx = top + i
            if idx >= len(items):
                break
            segs, target = items[idx]
            is_sel = idx == sel
            rbg = ('panel_sel' if focused else 'panel_sel_inactive') if is_sel else 'panel_bg'
            self.put(y0 + i, x0, ' ' * w, t.attr('fg', rbg))
            x = x0 + 1
            for text, col, flags in segs:
                self.put(y0 + i, x, text, t.attr('white' if is_sel and col in ('fg', 'panel_fg') else col, rbg, flags), w=x0 + w - x)
                x += swidth(text)
            self.click.append((y0 + i, x0, x0 + w, lambda tab=tab, idx=idx: self.list_click(tab, idx)))

    def draw_status(self):
        t = self.theme
        y = self.H - 1
        self.put(y, 0, ' ' * self.W, t.attr('panel_fg', 'status_bg'))
        b = self.buf
        right_parts = []
        if self.analyzer and self.analyzer.running:
            right_parts.append('⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'[self.spinner % 10] + ' Analyzing')
        if self.build_running:
            right_parts.append('⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'[self.spinner % 10] + ' Building')
        if self.intel and self.intel.loading:
            right_parts.append('Indexing JDK…')
        if self.project and self.project.big and not self.project.indexed:
            right_parts.append('Indexing project…')
        if self.vim_label():
            right_parts.append(self.vim_label())
        if b:
            right_parts.append('%d:%d' % (b.number(b.row) if getattr(b, 'big', False) else b.row + 1, b.col + 1))
            s = b.sel()
            if getattr(b, 'big', False):
                if s and s[1][0] - s[0][0] < 1000:
                    right_parts[-1] += ' (%d chars)' % len(b.get_range(*s))
                elif s:
                    right_parts[-1] += ' (%d lines)' % (s[1][0] - s[0][0] + 1)
                right_parts.append(self.status_right())
            elif s:
                chars = len(b.get_range(*s))
                right_parts[-1] += ' (%d chars)' % chars
            if not getattr(b, 'big', False):
                right_parts += [b.format.eol_name, b.encoding.upper() + (' BOM' if b.format.bom else ''), indent_name(b)]
            if b.conflict:
                right_parts.insert(0, tr('⚠ changed on disk'))
        lang = (b.lang if b and b.lang else None) or (self.project.config.get('lang') if self.project else None)
        if lang in OTHER_LANGS:
            right_parts.append(self.toolchain_label(lang))
        elif self.java_version:
            right_parts.append('Java ' + (self.java_version.split('.')[0] if not self.java_version.startswith('1.') else self.java_version) +
                               (' preview' if self.project and self.project.preview else ''))
        right = '  '.join(right_parts) + ' '
        rx = self.W - swidth(right)
        self.put(y, rx, right, t.attr('panel_fg', 'status_bg'))
        if self.project:
            self.click.append((y, rx, self.W, self.project_sdk_popup))
        # left: buttons for tool windows + message
        x = 1
        if not self.bottom_visible:
            for name in ('Run', 'Problems', 'Terminal') + self.ai_tabs():
                s = '%s %s' % (BOTTOM_ICONS.get(name) or assistant_icon(name), tr(name))
                self.put(y, x, s, t.attr('dim', 'status_bg'))
                self.click.append((y, x, x + swidth(s), lambda n=name: self.show_bottom(n, focus=True)))
                x += swidth(s) + 2
        msg, col = '', 'panel_fg'
        if self.status_text and time.time() - self.status_time < 8:
            msg, col = self.status_text, ('red' if self.status_err else 'panel_fg')
        elif b and b.diags:
            here = [d for d in b.diags if d.row == b.row]
            if here:
                here.sort(key=lambda d: (not d.is_error, abs(d.col - b.col)))
                d = here[0]
                msg, col = d.first_line(), 'red' if d.is_error else 'warning'
        if not msg and b and self._occ_cache and self._occ_cache[0][0] == b.uid and self._occ_cache[0][1] == b.version:
            name = self._occ_cache[0][2]
            in_file = len(self._occ_cache[1])
            total = self.usage_counts.get(name) if self.usage_counts else None
            if in_file:
                msg = '%s — %d in this file%s · Alt+F7 lists all usages' % (
                    name, in_file, (', %d in the project' % total) if total and total > in_file else '')
                col = 'dim' if in_file > 1 or (total or 0) > 1 else 'warning'
                if in_file <= 1 and (total or 0) <= 1:
                    msg = '%s — not used anywhere else' % name
        if not msg and not self.status_text:
            msg, col = 'F10 menu · Ctrl+N go to class · Ctrl+Space complete · Alt+Enter fix · Shift+F10/F5 run', 'dim'
        self.put(y, x, clip(trm(msg), max(0, rx - x - 2)), t.attr(col, 'status_bg'))

    # ------------------------------------------------------------- input
    def handle_key(self, k):
        if getattr(self, 'zoomed', None) is not None and self.zoomed_key(k):
            return                                             # the assistant in full screen gets the keys
        self.completion_keypress(k)
        self.macro_record_key(k)
        self.vim_record(k)
        self.tour_key(k)
        if k == 'Resize':
            self.H, self.W = self.term.size()
            self.resync_terminal()
            return
        if isinstance(k, curses.Mouse):
            self.handle_mouse(k)
            return
        if self.popups:
            top = self.popups[-1]
            consumed = top.key(self, k)
            self.popups = [p for p in self.popups if not p.done]
            if consumed:
                return
            if isinstance(k, str) and k in self.MENU_KEYS and not self.popups:
                pass
            else:
                return
        if not self.project:
            self.welcome_key(k)
            return
        if isinstance(k, str) and self.vim_key(k):
            return
        if self.completion and self.focus == 'editor':
            if self.completion_key(k):
                return
        if self.focus == 'find' and self.findbar:
            if self.find_key(k):
                return
        if getattr(self, 'bsel', None) and not isinstance(k, curses.Mouse):
            if k in ('C-c', 'C-S-c', 'C-Insert', 'M-w'):
                self.bsel_copy()
                self.bsel = None
                return
            if k not in ('FocusIn', 'FocusOut'):
                self.bsel = None
        if self.focus == 'bottom' and self.bottom_tab == 'Terminal' and self.terminal:
            if self.terminal_key(k):
                return
        fn = self.global_keymap().get(k) if isinstance(k, str) else None
        if fn:
            fn()
            return
        if self.focus == 'editor':
            self.editor_key(k)
        elif self.focus == 'project':
            self.project_key(k)
        elif self.focus == 'bottom':
            self.bottom_key(k)
        elif self.focus == 'find':
            self.focus = 'editor'
            self.editor_key(k)

    MENU_KEYS = {'M-f': 0, 'M-e': 1, 'M-v': 2, 'M-n': 3, 'M-c': 4, 'M-b': 5, 'M-u': 6, 'M-r': 6, 'M-g': 7, 'M-h': 8}

    def global_keymap(self):
        km = {
            'C-q': self.ctrl_q, 'C-s': self.save_all, 'M-1': self.toggle_project,
            'M-4': lambda: self.toggle_bottom('Run'), 'M-6': lambda: self.toggle_bottom('Problems'),
            'M-F12': lambda: self.toggle_bottom('Terminal'), 'M-t': lambda: self.toggle_bottom('Terminal'),
            'M-0': lambda: self.toggle_bottom('Build'), 'M-3': lambda: self.toggle_bottom('Find'),
            'M-2': lambda: self.toggle_bottom('TODO'),
            'M-a': lambda: self.toggle_bottom(self.ai_name()), 'M-S-a': self.claude_fullscreen,
            'M-\\': self.split_swap, 'C-M-\\': self.split_editor,
            'M-S-Left': lambda: self.move_tab(self.cur, self.cur - 1), 'M-S-Right': lambda: self.move_tab(self.cur, self.cur + 1),
            'M-9': lambda: self.toggle_bottom('Git'), 'C-M-k': self.run_karel, 'C-M-r': lambda: self.run_tests(),
            'M-8': lambda: self.toggle_bottom('Tests'), 'C-k': self.git_commit_dialog, 'M-S-k': self.git_push,
            'C-t': self.git_pull, 'M-S-h': self.local_history,
            'F10': lambda: self.open_menu(0), 'C-n': self.goto_class, 'C-e': self.recent_files_popup,
            'C-F12': self.file_structure, 'C-g': self.goto_line, 'C-F9': self.action_build,
            'S-F10': self.action_run, 'F5': self.action_run, 'M-S-F10': self.choose_run_config, 'F6': self.choose_run_config,
            'S-F9': self.action_debug, 'M-S-F9': lambda: self.choose_run_config(debug=True), 'F9': self.key_f9,
            'F8': lambda: self.debug_command('over'), 'F7': lambda: self.debug_command('into'),
            'S-F8': lambda: self.debug_command('out'), 'M-F9': lambda: self.debug_command('cursor'),
            'M-F8': self.evaluate_dialog, 'C-F8': self.toggle_breakpoint, 'M-5': lambda: self.toggle_bottom('Debug'),
            'C-F2': self.action_stop, 'C-F5': self.action_rerun, 'M-S-f': self.find_in_files,
            'M-F7': self.find_usages, 'C-M-Left': self.nav_go_back, 'C-M-Right': self.nav_go_forward,
            'M-Left': lambda: self.switch_tab(self.cur - 1), 'M-Right': lambda: self.switch_tab(self.cur + 1),
            'C-F4': lambda: self.close_tab(self.cur), 'S-Esc': self.hide_active_tool, 'M-F1': self.select_in_project,
            'F1': self.show_keymap, 'S-F1': self.show_keymap, 'C-M-S-s': self.settings_dialog, 'C-M-s': self.settings_dialog,
        }
        for key, idx in self.MENU_KEYS.items():
            km[key] = (lambda i=idx: self.open_menu(i))
        km.update(self.extra_keys())
        km.update({'M-7': self.toggle_structure, 'M-S-x': self.toggle_zen, 'M-S-p': lambda: self.toggle_zen(True),
                   'M-S-o': self.macro_toggle, 'M-S-i': self.macro_play, 'C-h': self.type_hierarchy, 'M-S-t': self.type_hierarchy,
                   'C-M-h': self.call_hierarchy, 'M-S-c': self.call_hierarchy, 'C-M-b': self.goto_implementation,
                   'C-u': self.goto_super, 'C-M-F10': self.io_tests})
        km.update(getattr(self, 'plugin_keys', {}))
        for key, fn in self.custom_key_actions().items():
            km[key] = fn
        if self.focus == 'bottom' and self.bottom_tab == 'Terminal':
            km = {k: v for k, v in km.items() if k.startswith(('M-', 'F', 'S-F', 'C-F', 'S-Esc', 'C-M-')) or k == 'C-q'}
        return km

    def visible_bottom_tabs(self):
        tabs = []
        for name in BOTTOM_TABS + list(AI_TABS):
            if name in AI_TABS and name not in self.ai_tabs():
                continue
            if name in OPTIONAL_TABS and name != self.bottom_tab:
                if name == 'Karel' and not getattr(self, 'karel_frames', None):
                    continue
                if name == 'Coverage' and not getattr(self, 'coverage', None):
                    continue
                if name == 'Profiler' and not self.lists.get('Profiler'):
                    continue
                if name == 'Variables' and not self.lists.get('Variables'):
                    continue
                if name == 'HTTP' and self.http_console is None:
                    continue
                if name == 'Database' and not (self.project and self.databases()):
                    continue
                if name == 'Containers' and not (self.project and self.has_containers()):
                    continue
            tabs.append(name)
        return tabs + list(getattr(self, 'plugin_windows', {}))

    def toolchain_label(self, lang):
        cache = getattr(self, '_tool_labels', None)
        if cache is None:
            cache = self._tool_labels = {}
        if lang == 'asm' and self.buf and self.buf.path and self.buf.path.lower().endswith('.s'):
            lang = 'gas'
        if lang not in cache:
            from .languages import compiler, python_exe, tool_version
            import re as _re
            if lang == 'python':
                v = tool_version([python_exe() or 'python3', '--version'])
                cache[lang] = v.replace('Python', 'Python').strip() or 'Python ?'
            elif lang in ('go', 'javascript', 'typescript', 'kotlin'):
                from .languages import go_exe, node_exe, kotlinc_exe
                exe = {'go': go_exe, 'javascript': node_exe, 'typescript': node_exe, 'kotlin': kotlinc_exe}[lang]()
                v = tool_version([exe, 'version' if lang == 'go' else '-version' if lang == 'kotlin' else '--version']) if exe else ''
                m = _re.search(r'(\d+\.\d+(?:\.\d+)?)', v)
                name = {'go': 'Go', 'javascript': 'Node', 'typescript': 'Node', 'kotlin': 'Kotlin'}[lang]
                cache[lang] = ('%s %s' % (name, m.group(1))) if m else '%s (not installed)' % name
            elif lang in ('asm', 'gas'):
                from . import asm
                v = tool_version([shutil.which('as') or 'as', '--version'] if lang == 'gas' else [asm.nasm_exe() or 'nasm', '-v'])
                m = _re.search(r'(\d+\.\d+(?:\.\d+)?)', v)
                cache[lang] = ('GNU as' if lang == 'gas' else 'NASM') + (' ' + m.group(1) if m else ' (not installed)')
            elif lang == 'rust':
                from .languages import rustc
                rc_ = rustc()
                v = tool_version([rc_, '--version']) if rc_ else ''
                m = _re.search(r'(\d+\.\d+(?:\.\d+)?)', v)
                cache[lang] = ('rustc %s' % m.group(1)) if m else 'rustc (not installed)'
            else:
                cc = compiler(lang)
                v = tool_version([cc, '--version']) if cc else ''
                m = _re.search(r'(\d+\.\d+)', v)
                name = os.path.basename(cc) if cc else ('gcc' if lang == 'c' else 'g++')
                cache[lang] = ('%s %s' % (name, m.group(1)) if m else name + ' (not installed)') + (
                    '' if shutil.which('gdb') else ' · no gdb')
        return cache[lang]

    def ctrl_q(self):
        """IntelliJ: Ctrl+Q is Quick Documentation in the editor; elsewhere it exits."""
        b = self.buf
        if self.focus == 'editor' and b and b.lang and self.caret_symbol(b):
            self.quick_doc()
        else:
            self.action_exit()

    def welcome_key(self, k):
        items = getattr(self, 'welcome_items', [])
        if k == 'C-q' or k == 'Esc':
            self.quit = True
        elif k == 'Up':
            self.welcome_sel = max(0, self.welcome_sel - 1)
        elif k == 'Down':
            self.welcome_sel = min(len(items) - 1, self.welcome_sel + 1)
        elif k == 'Enter':
            self.welcome_activate(self.welcome_sel)
        elif k in ('n', 'N'):
            self.new_project_dialog()
        elif k in ('o', 'O'):
            self.open_project_dialog()
        elif k in ('c', 'C'):
            self.clone_dialog()

    def welcome_activate(self, i):
        items = getattr(self, 'welcome_items', [])
        if not (0 <= i < len(items)):
            return
        v = items[i][2]
        if v == 'new':
            self.new_project_dialog()
        elif v == 'open':
            self.open_project_dialog()
        elif v == 'clone':
            self.clone_dialog()
        else:
            self.open_project(v)

    def completion_key(self, k):
        c = self.completion
        if k in ('Up', 'C-p'):
            c.move(-1)
        elif k in ('Down', 'C-n'):
            c.move(1)
        elif k == 'PgUp':
            c.sel = max(0, c.sel - 10)
        elif k == 'PgDn':
            c.sel = min(len(c.items) - 1, c.sel + 10)
        elif k in ('Enter', 'Tab'):
            self.accept_completion(c.items[c.sel], replace_word=(k == 'Tab'))
        elif k == 'Esc':
            self.completion = None
        else:
            return False
        return True

    def find_key(self, k):
        fb = self.findbar
        b = self.buf
        if b is None:
            return False
        if k == 'Esc':
            self.findbar = None
            self.focus = 'editor'
            return True
        if k in ('Enter', 'F3', 'Down') and not (fb.replace and fb.field == 1 and k == 'Enter'):
            self.find_next(1)
            return True
        if k in ('S-F3', 'Up', 'S-Enter'):
            self.find_next(-1)
            return True
        if k == 'Enter' and fb.field == 1:
            self.replace_current()
            return True
        if k in ('Tab', 'S-Tab') and fb.replace:
            fb.field = 1 - fb.field
            return True
        if k == 'M-c':
            fb.case = not fb.case
        elif k == 'M-x':
            fb.regex = not fb.regex
        elif k == 'M-w':
            fb.words = not fb.words
        elif k == 'M-a' and fb.replace:
            self.replace_all()
            return True
        elif k in ('C-f', 'C-r'):
            fb.replace = fb.replace or k == 'C-r'
            fb.field = 0
            return True
        else:
            edit = fb.find if fb.field == 0 else fb.repl
            if not edit.key(k):
                return False
            if fb.field == 1:
                return True
        fb.key_cache = None
        matches = fb.compute(b)
        if getattr(b, 'big', False):
            if matches or getattr(fb, 'rx', None) is not None and fb.find.text:
                self.big_find(1, inclusive=True)
            return True
        if matches:
            pos = (b.sel()[0] if b.sel() else (b.row, b.col))
            for r, c1, c2 in matches:
                if (r, c1) >= pos:
                    self.select_match(r, c1, c2)
                    break
            else:
                self.select_match(*matches[0])
        return True

    def terminal_key(self, k):
        from .terminal import key_to_bytes
        term = self.terminal
        if k == 'Esc' and term.emu.alt is None:     # full-screen programs (vim, less, htop) get Esc themselves
            self.focus = 'editor'
            return True
        if k in ('S-PgUp', 'S-Up'):
            term.scroll += 5 if k == 'S-PgUp' else 1
            return True
        if k in ('S-PgDn', 'S-Down'):
            term.scroll = max(0, term.scroll - (5 if k == 'S-PgDn' else 1))
            return True
        full_screen = term.emu.alt is not None
        if isinstance(k, str) and k in self.global_keymap() and not (full_screen and re.match(r'^(?:[SCM]-)*F\d+$', k)):
            return False      # IDE shortcuts win, except function keys inside full-screen programs (mc, htop)
        if not term.alive:
            if k == 'Enter':
                y0, x0, h, w = self.r_bottom
                term.start(max(10, w - 2), max(3, h - 1))
            return True
        data = key_to_bytes(k, term.emu)
        if data is not None:
            term.scroll = 0
            term.write(data)
            return True
        return False

    # -------------------------------------------------------------- mouse
    def handle_mouse(self, ev):
        x, y, bstate = ev.x, ev.y, ev.bstate
        if getattr(self, 'zoomed', None) is not None:          # the assistant in full screen: the wheel scrolls, a drag selects
            if bstate & curses.HOVER:
                return
            if bstate & curses.BUTTON4_PRESSED:
                self.zoomed.scroll += 3
                self.bsel = None
            elif bstate & curses.BUTTON5_PRESSED:
                self.zoomed.scroll = max(0, self.zoomed.scroll - 3)
                self.bsel = None
            elif bstate & curses.BUTTON1_RELEASED:
                if self.mouse_down and self.mouse_down[0] == 'bsel':
                    self.bsel_mouse('release', y, x)
                self.mouse_down = None
            elif bstate & curses.REPORT_MOUSE_POSITION and not bstate & curses.HOVER:
                if self.mouse_down and self.mouse_down[0] == 'bsel':
                    self.bsel_mouse('drag', y, x)
            elif bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                self.bsel_mouse('press', y, x)
                self.mouse_down = ('bsel',) if getattr(self, 'bsel_anchor', None) else None
            self.dirty = True
            return
        B4 = curses.BUTTON4_PRESSED
        B5 = curses.BUTTON5_PRESSED
        press = bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED)
        dbl = bstate & curses.BUTTON1_DOUBLE_CLICKED
        if bstate & curses.HOVER:
            if (y, x) != getattr(self, 'mouse_at', None):
                self.mouse_at = (y, x)
                if self.popups and hasattr(self.popups[-1], 'hover_region'):
                    self.popups[-1].hover_region(y, x)  # a menu chooses the item under the mouse now, before it is drawn
                    self.dirty = True
                elif self.popups or self.mouse_region_at(y, x) != getattr(self, 'mouse_region', None):
                    self.dirty = True                   # what is under the mouse is lit: a frame only when that changes
            if self.project and not self.popups:
                self.on_hover(y, x)
            return
        self.hover = None
        if bstate & curses.BUTTON3_PRESSED and self.project and not self.popups:
            self.completion = None
            self.context_menu(y, x)
            return
        if self.popups:
            self.popups[-1].mouse(self, y, x, bstate)
            self.popups = [p for p in self.popups if not p.done]
            return
        if not self.project:
            if press or dbl:
                for ry, x1, x2, cb in self.click:
                    if ry == y and x1 <= x < x2:
                        cb()
                        return
            return
        if self.completion and self._mouse_completion(y, x, bstate, press or dbl):
            return
        if bstate & (B4 | B5):
            d = -3 if bstate & B4 else 3
            self.scroll_at(y, x, d)
            return
        motion = bstate & curses.REPORT_MOUSE_POSITION
        if bstate & curses.BUTTON1_RELEASED:
            if self.mouse_down and self.mouse_down[0] == 'editor':
                self.editor_click(y, x, drag=True)
            elif self.mouse_down and self.mouse_down[0] == 'bsel':
                self.bsel_mouse('release', y, x)
            self.mouse_down = None
            return
        if motion and self.mouse_down:
            self._mouse_drag(y, x)
            return
        if not (press or dbl):
            return
        ignore, self.ignore_double = self.ignore_double, False
        if dbl and ignore:
            return
        self.bsel_mouse('press', y, x)
        if getattr(self, 'bsel_anchor', None):
            self.mouse_down = ('bsel',)
        for ry, x1, x2, cb in self.click:
            if ry == y and x1 <= x < x2:
                cb()
                return
        py, px, ph, pw = self.r_project
        if pw and x == px + pw and py <= y < py + ph:
            self.mouse_down = ('split',)
            return
        by, bx, bh, bw = self.r_bottom
        if bh and y == by:
            self.mouse_down = ('hsplit',)
            return
        if pw and py <= y < py + ph and px <= x < px + pw:
            self._mouse_tree(y, x, dbl)
            return
        ey, ex, eh, ew = self.r_editor
        if ey < y < ey + eh and ex <= x < ex + ew:
            self._mouse_editor(y, x, bstate, dbl)
            return
        if bh and by < y < by + bh:
            self.focus = 'bottom'

    def _mouse_completion(self, y, x, bstate, press):
        """A click or the wheel on the list of suggestions -> True when it was there (a click elsewhere closes it)."""
        cy, cx, ch, cw_ = self.completion.rect
        if cy <= y < cy + ch and cx <= x < cx + cw_:
            if press:
                idx = self.completion.top + y - cy
                if 0 <= idx < len(self.completion.items):
                    self.completion.sel = idx
                    self.accept_completion(self.completion.items[idx])
            elif bstate & curses.BUTTON4_PRESSED:
                self.completion.move(-1)
            elif bstate & curses.BUTTON5_PRESSED:
                self.completion.move(1)
            return True
        if bstate & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
            self.completion = None
        return False

    def _mouse_drag(self, y, x):
        """The mouse moves with the button down: selection, column selection, the borders of the panels, a tab."""
        what = self.mouse_down[0]
        if what == 'editor':
            self.editor_click(y, x, drag=True)
        elif what == 'column':
            self.column_drag(y, x)
        elif what == 'bsel':
            self.bsel_mouse('drag', y, x)
        elif what == 'split':
            self.project_w = max(16, min(self.W - 30, x))
        elif what == 'hsplit':
            self.bottom_h = max(4, min(self.H - 8, self.H - 1 - y))
        elif what == 'tab':
            for ty_, x1, x2, j in getattr(self, 'tab_spans', []):
                if x1 <= x < x2 and j != self.cur:
                    self.move_tab(self.cur, j)
                    break

    def _mouse_tree(self, y, x, dbl):
        """A click in the project tree: select; the arrow, a double click or a second click opens."""
        py, px, ph, pw = self.r_project
        self.focus = 'project'
        idx = self.tree_top + (y - py - 1)
        if 0 <= idx < len(self.tree_nodes):
            n = self.tree_nodes[idx]
            was = self.tree_sel == idx
            self.tree_sel = idx
            arrow_x = px + 1 + n.depth * 2
            if n.is_dir and (x <= arrow_x + 1 or dbl or was):
                self.toggle_dir(n.path)
            elif not n.is_dir and (dbl or was):
                self.open_file(n.path)

    def _mouse_editor(self, y, x, bstate, dbl):
        """A click in the editor: the find bar, a breakpoint in the gutter, the caret (Shift selects, Ctrl goes to the
        declaration, Alt starts a column, a double click selects the word)."""
        ey, ex, eh, ew = self.r_editor
        if self.findbar and y <= ey + (2 if self.findbar.replace else 1):
            self.focus = 'find'
            return
        self.focus = 'editor'
        ty, tx, th, tw = self.text_rect
        if self.buf and x < tx and ty <= y < ty + th and x != ex + 1:
            rows = getattr(self, 'screen_rows', None)
            row = (rows[y - ty][0] if y - ty < len(rows) else len(self.buf.lines)) if rows else self.buf.top + (y - ty)
            if row < len(self.buf.lines):
                self.toggle_breakpoint(row)
            return
        ctrl = bstate & getattr(curses, 'BUTTON_CTRL', 0)
        shift = bstate & getattr(curses, 'BUTTON_SHIFT', 0)
        alt = bstate & getattr(curses, 'BUTTON_ALT', 0)
        self._alt_shift_click = bool(shift and alt)
        self.editor_click(y, x, shift=bool(shift) and not alt)
        self._alt_shift_click = False
        if dbl:
            self.select_word()
        elif ctrl:
            self.goto_declaration()
        elif alt and not shift and self.buf:
            self.column_start(y, x)
        else:
            self.mouse_down = ('editor',)

    def scroll_at(self, y, x, d):
        py, px, ph, pw = self.r_project
        by, bx, bh, bw = self.r_bottom
        if pw and py <= y < py + ph and x < px + pw:
            self.tree_top = max(0, self.tree_top + d)
            self.tree_sel = max(self.tree_top, min(self.tree_sel, self.tree_top + ph - 2))
        elif bh and by <= y < by + bh:
            if self.bottom_tab == 'Run':
                self.run_scroll = max(0, self.run_scroll - d)
            elif self.bottom_tab == 'Terminal' and self.terminal:
                emu = self.terminal.emu
                if emu.alt is not None:          # full-screen program: the wheel scrolls inside it (arrow keys)
                    key = ('\x1bO' if emu.app_cursor else '\x1b[') + ('A' if d < 0 else 'B')
                    self.terminal.write(key * min(abs(d), 3))
                else:
                    self.terminal.scroll = max(0, self.terminal.scroll - d)
            elif self.bottom_tab in AI_TABS:
                ch = self.claude_chat()
                ch.scroll = max(0, ch.scroll - d)     # clamped to the history length when drawn
            elif self.bottom_tab == 'Karel':
                self.karel_key('Left' if d < 0 else 'Right')
            elif self.bottom_tab == 'Debug':
                if self.debug:
                    self.debug_key('Up' if d < 0 else 'Down')
            else:
                tab = self.bottom_tab
                items = self.lists.get(tab, [])
                self.list_sel[tab] = max(0, min(len(items) - 1, self.list_sel.get(tab, 0) + d))
        elif self.buf:
            b = self.buf
            b.top = max(0, min(len(b.lines) - 1, b.top + d))
            self.follow_caret = False

    def editor_click(self, y, x, shift=False, drag=False):
        b = self.buf
        if not b:
            return
        ty, tx, th, tw = self.text_rect
        r, c = self.screen_to_pos(y, max(x, tx))
        if x < tx:
            c = 0
        self.completion = None
        if drag:
            if b.anchor is None:
                b.anchor = (b.row, b.col)
            b.row, b.col = r, c
        elif getattr(self, '_alt_shift_click', False):
            editorx.add_caret(b, r, c)
        else:
            b.carets = []
            b.move_to(r, c, select=shift)
        self.follow_caret = True
