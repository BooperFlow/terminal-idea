"""A real App without a terminal: fake input, frames kept in memory, config and cache in a temporary folder."""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
HOME = tempfile.mkdtemp(prefix='tidea-home-')
# must be set before tidea.project is imported (it reads the folders once)
os.environ.update(XDG_CONFIG_HOME=os.path.join(HOME, 'config'), XDG_CACHE_HOME=os.path.join(HOME, 'cache'),
                  APPDATA=os.path.join(HOME, 'config'), LOCALAPPDATA=os.path.join(HOME, 'cache'))

from tidea import app as app_module  # noqa: E402
from tidea import i18n, trust  # noqa: E402
from tidea.actions import ActionsMixin  # noqa: E402

i18n._lang = 'en'


class FakeTerm:
    def __init__(self, h=40, w=140):
        self.h, self.w = h, w

    def size(self):
        return self.h, self.w

    def read_key(self, timeout=0):
        return None


def make_app(root, files=(), services=False, trusted=True):
    """Open the folder root as a project; analysis, indexing and language servers stay off unless services=True."""
    if trusted:
        trust.set_trust(root, True)
    real_start = ActionsMixin.start_services
    if not services:
        def start(self):
            from tidea.git import Git
            from tidea.diffview import LocalHistory
            from tidea.project import CACHE_HOME
            self.history = LocalHistory(CACHE_HOME)
            self.git = Git(self.project.root, held=not self.project.trusted)
            self.vcs_stamp = 0
        ActionsMixin.start_services = start
    try:
        a = app_module.App(FakeTerm(), root)
    finally:
        ActionsMixin.start_services = real_start
    a.screen.flush = lambda cursor=None: None
    a.popups = []
    a.clipboard.copy_cmd = a.clipboard.paste_cmd = None       # the system clipboard stays untouched
    a.clipboard.windows = a.clipboard.osc52 = False
    for f in files:
        a.open_file(os.path.join(root, f))
    return a


def screen_text(a):
    a.draw()
    return '\n'.join(''.join(c[0] for c in row) for row in a.screen.cells)


def keys(a, *seq):
    """Send keys; a plain string of several characters is typed character by character unless it is a key name."""
    for k in seq:
        a.handle_key(k)


def typed(a, text):
    for ch in text:
        a.handle_key(ch)
