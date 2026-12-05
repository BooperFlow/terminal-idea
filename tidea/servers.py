"""Language servers in the interface: file structure, symbols of the whole project, installing a missing server."""
import os
import threading
import time

from . import lsp
from .util import fuzzy, rel
from .widgets import ConfirmDialog, ListItem
from . import errlog

# SymbolKind of the protocol -> icon
ICON = {2: 'package', 3: 'package', 4: 'package', 5: 'class', 6: 'method', 7: 'field', 8: 'field', 9: 'ctor', 10: 'enum', 11: 'interface',
        12: 'method', 13: 'var', 14: 'const', 19: 'class', 22: 'const', 23: 'class', 26: 'class'}
TYPES = (5, 10, 11, 19, 23, 26)
OUTLINE_LANGS = ('c', 'cpp', 'rust', 'go', 'javascript', 'typescript', 'kotlin')      # the IDE reads the others well itself


class ServersMixin:
    # ================================================================ file structure
    def _outline_client(self, b):
        manager = getattr(self, 'lsp', None)
        if not b or not b.path or b.lang not in OUTLINE_LANGS or not manager or not manager.active(b.lang):
            return None
        c = manager.clients[b.lang]
        return c if c.capabilities.get('documentSymbolProvider') else None

    def request_outline(self, b, wait=0):
        """Ask the server for the structure of the file; the answer is kept in b.outline = (version, items)."""
        c = self._outline_client(b)
        if c is None or (b.outline and b.outline[0] == b.version):
            return
        if not wait and (b.outline_busy or time.time() - getattr(b, '_last_edit_time', 0) < 0.6):
            return
        version, text, path = b.version, b.text(), b.path
        b.outline_busy = True
        answered = threading.Event()

        def work():
            try:
                c.sync(path, text)
                items = [ListItem('  ' * depth + name, detail, (row, col), ICON.get(kind, 'var')) for depth, name, detail, kind, row, col in c.outline(path)]
            except Exception:  # noqa: BLE001 - the IDE's own structure is shown instead
                items = []
            if not b.outline or b.outline[0] < version:
                b.outline = (version, items)
            b.outline_busy = False
            answered.set()

            def done():
                self.dirty = True
            self.post(done)
        threading.Thread(target=work, daemon=True).start()
        if wait:
            answered.wait(wait)

    def server_outline(self, b):
        """Items of the last answer (the text may have changed a little since), or []."""
        return b.outline[1] if b.outline and self._outline_client(b) else []

    # ================================================================ symbols of the project
    def search_server_symbols(self, popup, query):
        """Ask the running servers for symbols like query; popup.server_found(query, items) gets the answer."""
        manager = getattr(self, 'lsp', None)
        clients = [c for lang, c in list(manager.clients.items()) if manager.active(lang) and c.capabilities.get('workspaceSymbolProvider')] if manager else []
        if len(query) < 2 or not clients or popup.server_query == query:
            return
        popup.server_query = query
        root = os.path.realpath(self.project.root)

        def work():
            time.sleep(0.15)
            if popup.server_query != query:             # typed on
                return
            found = []
            for c in {id(c): c for c in clients}.values():
                try:
                    for name, container, kind, path, row, col in c.workspace_symbols(query):
                        path = os.path.realpath(path)
                        if path.startswith(root + os.sep):
                            it = ListItem(name, container, (path, row, col), ICON.get(kind, 'var'), right=rel(path, root))
                            found.append((kind in TYPES, it))
                except Exception:  # noqa: BLE001 - the IDE's own index stays
                    errlog.note()
                    continue
            self.post(lambda: popup in self.popups and popup.server_query == query and popup.server_found(found))
        threading.Thread(target=work, daemon=True).start()

    # ================================================================ installing
    def lsp_failed(self, client):
        if client.lang not in self.lsp.expected:
            self.status('%s does not start: Code > Install Language Server…' % client.name, error=True)

    def lsp_crashed(self, client):
        if self.lsp and self.lsp.crashed(client):
            self.status('%s stopped unexpectedly and was started again' % client.name)
        elif self.lsp and self.lsp.clients.get(client.lang) is client:
            self.status('%s keeps stopping: the IDE goes on without it' % client.name, error=True)

    def install_language_server(self):
        b = self.buf
        if not b or not b.lang or b.lang not in lsp.SERVERS:
            self.status('Open a source file: its language decides which server is installed')
            return
        manager = getattr(self, 'lsp', None)
        if manager and manager.active(b.lang):
            self.status('%s is already running' % manager.clients[b.lang].name)
            return
        command, lang = lsp.install_command(b.lang), b.lang
        if not command:
            self.status('Install it yourself: %s' % lsp.INSTALL_HINT.get(lang, lsp.SERVERS[lang][0][0]))
            return

        def go():
            if manager:
                manager.expect(lang)
            self.run_in_terminal(command)
        self.popups.append(ConfirmDialog('Install Language Server', 'This command runs in the terminal:\n%s' % command, [('Install', go), ('Cancel', None)]))

    def add_menus(self, menus):
        for title, items in menus:
            if title == 'Code':
                at = next(i for i, it in enumerate(items) if it and it[0] == 'Parameter Info')
                items.insert(at + 1, ('Install Language Server…', '', self.install_language_server))


def matching(found, types, query, known):
    """The server's symbols for a tab of Search Everywhere, without those the IDE has found itself."""
    res = []
    for is_type, it in found:
        score = fuzzy(query, it.label)
        if is_type == types and score is not None and it.value[:2] not in known:
            it.score = score
            res.append(it)
    return res
