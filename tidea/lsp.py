"""Language Server Protocol client: clangd (C/C++), pylsp / pyright (Python), jdtls (Java, when installed)."""
import json
import os
import queue
import shutil
import subprocess
import threading
import sys
import time
from urllib.parse import quote, unquote, urlparse

from . import lombok, textfile
from .osdep import WINDOWS, kill_tree, popen_group_kwargs

SERVERS = {
    'c': [['clangd', '--background-index', '--header-insertion=never', '--log=error']],
    'cpp': [['clangd', '--background-index', '--header-insertion=never', '--log=error']],
    'python': [['pylsp'], ['pyright-langserver', '--stdio'], ['basedpyright-langserver', '--stdio']],
    'java': [['jdtls']],
    'rust': [['rust-analyzer']],
    'go': [['gopls']],
    'javascript': [['typescript-language-server', '--stdio']],
    'typescript': [['typescript-language-server', '--stdio']],
    'kotlin': [['kotlin-language-server']],
    'asm': [['asm-lsp']],
}
LANG_ID = {'c': 'c', 'cpp': 'cpp', 'python': 'python', 'java': 'java', 'rust': 'rust', 'go': 'go', 'javascript': 'javascript',
           'typescript': 'typescript', 'kotlin': 'kotlin', 'asm': 'asm'}
INSTALL_HINT = {'c': 'sudo apt install clangd', 'cpp': 'sudo apt install clangd', 'python': 'sudo apt install python3-pylsp',
                'java': 'install Eclipse jdtls and put "jdtls" on PATH', 'rust': 'sudo apt install rust-analyzer',
                'go': 'sudo apt install gopls', 'javascript': 'npm install -g typescript-language-server typescript',
                'typescript': 'npm install -g typescript-language-server typescript', 'kotlin': 'install kotlin-language-server'}
if WINDOWS:
    INSTALL_HINT = {'c': 'winget install LLVM.LLVM (clangd)', 'cpp': 'winget install LLVM.LLVM (clangd)',
                    'python': 'pip install python-lsp-server', 'java': 'install Eclipse jdtls and put "jdtls" on PATH',
                    'rust': 'rustup component add rust-analyzer'}
elif sys.platform == 'darwin':
    INSTALL_HINT = {'c': 'brew install llvm', 'cpp': 'brew install llvm', 'python': 'brew install python-lsp-server', 'java': 'brew install jdtls',
                    'rust': 'brew install rust-analyzer', 'go': 'brew install gopls', 'javascript': 'brew install typescript-language-server',
                    'typescript': 'brew install typescript-language-server', 'kotlin': 'brew install kotlin-language-server'}
# inlay hints and other per-server settings
INIT_OPTIONS = {
    'java': {'settings': {'java': {'inlayHints': {'parameterNames': {'enabled': 'literals'}}}}},
    'typescript': {'preferences': {'includeInlayParameterNameHints': 'literals', 'includeInlayVariableTypeHints': False}},
    'javascript': {'preferences': {'includeInlayParameterNameHints': 'literals'}},
    'go': {'hints': {'parameterNames': True, 'assignVariableTypes': False}},
}
SETTINGS = {
    'go': {'gopls': {'hints': {'parameterNames': True}}},
    'rust': {'rust-analyzer': {'workspace': {'symbol': {'search': {'kind': 'all_symbols'}}}, 'inlayHints': {'parameterHints': {'enable': True}, 'typeHints': {'enable': True}}}},
    'python': {'basedpyright.analysis': {'inlayHints': {'callArgumentNames': True}},
               'python.analysis': {'inlayHints': {'callArgumentNames': 'partial'}}},
}
KIND = {1: 'var', 2: 'method', 3: 'method', 4: 'method', 5: 'field', 6: 'var', 7: 'class', 8: 'interface', 9: 'package',
        10: 'field', 12: 'var', 13: 'enum', 14: 'keyword', 15: 'template', 20: 'const', 21: 'const', 22: 'class', 25: 'class'}


def path_to_uri(path):
    p = os.path.abspath(path).replace('\\', '/')
    if not p.startswith('/'):
        p = '/' + p
    return 'file://' + quote(p)


def uri_to_path(uri):
    p = unquote(urlparse(uri).path)
    if WINDOWS and len(p) > 2 and p[0] == '/' and p[2] == ':':
        p = p[1:]
    return os.path.normpath(p)


# The protocol counts columns in UTF-16 units: an emoji is two of them, but one character of a Python string.
def to_units(line, col):
    return col if line.isascii() else col + sum(c > '\uffff' for c in line[:col])


def from_units(line, units):
    if line.isascii():
        return units
    for i, c in enumerate(line):
        if units <= 0:
            return i
        units -= 2 if c > '\uffff' else 1
    return len(line) + max(0, units)


def line_at(lines, row):
    return lines[row] if 0 <= row < len(lines) else ''


def find_server(lang):
    for cmd in SERVERS.get(lang, []):
        if shutil.which(cmd[0]):
            return [shutil.which(cmd[0])] + cmd[1:]
    return None


def install_command(lang):
    """A command that can be run as it is, or None."""
    if lang == 'rust' and shutil.which('rustup'):           # a rustup toolchain has its own copy
        return 'rustup component add rust-analyzer'
    command = INSTALL_HINT.get(lang, '').split(' (')[0]
    words = command.split()
    return command if words and shutil.which(words[1] if words[0] == 'sudo' else words[0]) else None


class LspError(Exception):
    pass


class LspClient:
    def __init__(self, app, lang, root, cmd):
        self.app, self.lang, self.root, self.cmd = app, lang, root, cmd
        self.proc = None
        self.next_id = 0
        self.pending = {}
        self.lock = threading.Lock()
        self.ready = threading.Event()
        self.versions = {}          # path -> version sent
        self.capabilities = {}
        self.dead = False
        self.stopped = False        # by the IDE
        self.name = os.path.basename(cmd[0])

    def start(self):
        try:
            self.proc = subprocess.Popen(self.cmd, cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, **popen_group_kwargs())
        except OSError as e:
            self.dead = True
            raise LspError(str(e))
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._initialize, daemon=True).start()

    def _initialize(self):
        try:
            res = self.request('initialize', {
                'processId': os.getpid(), 'rootUri': path_to_uri(self.root), 'rootPath': self.root,
                'workspaceFolders': [{'uri': path_to_uri(f), 'name': os.path.basename(f)} for f in [self.root] + (self.app.project.folders if self.app.project else [])],
                'capabilities': {
                    'textDocument': {
                        'synchronization': {'didSave': True, 'dynamicRegistration': False},
                        'completion': {'completionItem': {'snippetSupport': False, 'documentationFormat': ['plaintext', 'markdown']}},
                        'hover': {'contentFormat': ['plaintext', 'markdown']},
                        'signatureHelp': {'signatureInformation': {'documentationFormat': ['plaintext', 'markdown']}},
                        'definition': {}, 'references': {}, 'rename': {'prepareSupport': False},
                        'publishDiagnostics': {'relatedInformation': False},
                        'codeAction': {'codeActionLiteralSupport': {'codeActionKind': {'valueSet': [
                            '', 'quickfix', 'refactor', 'refactor.extract', 'refactor.inline', 'refactor.rewrite',
                            'source', 'source.organizeImports']}}, 'resolveSupport': {'properties': ['edit']},
                            'dataSupport': True, 'isPreferredSupport': True, 'disabledSupport': True},
                        'inlayHint': {'dynamicRegistration': False},
                        'documentSymbol': {'hierarchicalDocumentSymbolSupport': True},
                    },
                    'workspace': {'workspaceEdit': {'documentChanges': True, 'resourceOperations': ['create', 'rename', 'delete']}, 'workspaceFolders': True,
                                  'applyEdit': True, 'executeCommand': {'dynamicRegistration': False},
                                  'configuration': True, 'symbol': {'dynamicRegistration': False}},
                }, 'initializationOptions': INIT_OPTIONS.get(self.lang, {})}, timeout=60)
            self.capabilities = (res or {}).get('capabilities', {})
            self.notify('initialized', {})
            self.ready.set()
        except LspError:
            self.dead = True
            if not self.stopped:
                self.app.post(lambda: self.app.lsp_failed(self))

    # -------------------------------------------------------------- transport
    def _send(self, msg):
        data = json.dumps(msg, ensure_ascii=False).encode('utf-8', 'replace')
        try:
            self.proc.stdin.write(b'Content-Length: %d\r\n\r\n' % len(data) + data)
            self.proc.stdin.flush()
        except (OSError, ValueError):
            self.dead = True
            self._close_input()
            raise LspError('%s is not running' % self.name)

    def _close_input(self):
        """The input of a server that has ended: closed now, or what is left in its buffer would be written when it is
        collected, and Python would print the broken pipe."""
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass

    def _reader(self):
        f = self.proc.stdout
        while True:
            length = None
            while True:
                line = f.readline()
                if not line:
                    self.dead = True
                    self._close_input()
                    for q in list(self.pending.values()):
                        q.put({'error': {'message': 'server exited'}})
                    if self.ready.is_set() and not self.stopped:
                        self.app.post(lambda: self.app.lsp_crashed(self))
                    return
                line = line.strip()
                if not line:
                    break
                if line.lower().startswith(b'content-length:'):
                    length = int(line.split(b':', 1)[1])
            if length is None:
                continue
            body = f.read(length)
            try:
                msg = json.loads(body.decode('utf-8', 'replace'))
            except ValueError:
                continue
            if 'id' in msg and ('result' in msg or 'error' in msg):
                q = self.pending.pop(msg['id'], None)
                if q:
                    q.put(msg)
            elif 'method' in msg:
                self._on_server_message(msg)

    def _on_server_message(self, msg):
        method = msg['method']
        if method == 'textDocument/publishDiagnostics':
            p = msg.get('params', {})
            path = uri_to_path(p.get('uri', ''))
            self.app.post(lambda: self.app.lsp_diagnostics(self.lang, path, p.get('diagnostics', [])))
        elif 'id' in msg:      # server requests (workspace/configuration, window/workDoneProgress/create, …)
            result = None
            if method == 'workspace/configuration':
                result = [SETTINGS.get(self.lang, {}).get((it or {}).get('section', ''), None)
                          for it in msg.get('params', {}).get('items', [])]
            elif method == 'workspace/applyEdit':
                edit = msg.get('params', {}).get('edit') or {}
                self.app.post(lambda: self.app.apply_workspace_edit(edit))
                result = {'applied': True}
            try:
                self._send({'jsonrpc': '2.0', 'id': msg['id'], 'result': result})
            except LspError:
                pass

    def request(self, method, params, timeout=10):
        if self.dead:
            raise LspError('%s is not running' % self.name)
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            q = queue.Queue()
            self.pending[rid] = q
        self._send({'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params})
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty:
            self.pending.pop(rid, None)
            raise LspError('%s did not answer %s' % (self.name, method))
        if 'error' in msg:
            raise LspError(msg['error'].get('message', 'error'))
        return msg.get('result')

    def notify(self, method, params):
        self._send({'jsonrpc': '2.0', 'method': method, 'params': params})

    # -------------------------------------------------------------- documents
    def sync(self, path, text):
        """didOpen / didChange (full text) when the content changed."""
        if not self.ready.is_set() or self.dead:
            return
        uri = path_to_uri(path)
        st = self.versions.get(path)
        if st is None:
            self.versions[path] = (1, text)
            self.notify('textDocument/didOpen', {'textDocument': {'uri': uri, 'languageId': LANG_ID[self.lang],
                                                                  'version': 1, 'text': text}})
        elif st[1] != text:
            v = st[0] + 1
            self.versions[path] = (v, text)
            self.notify('textDocument/didChange', {'textDocument': {'uri': uri, 'version': v},
                                                   'contentChanges': [{'text': text}]})

    def close_doc(self, path):
        if path in self.versions and not self.dead:
            self.versions.pop(path)
            try:
                self.notify('textDocument/didClose', {'textDocument': {'uri': path_to_uri(path)}})
            except LspError:
                pass

    def pos(self, path, row, col):
        return {'textDocument': {'uri': path_to_uri(path)},
                'position': {'line': row, 'character': to_units(line_at(self.lines(path), row), col)}}

    def lines(self, path):
        """The text the server knows: the open document, or the file."""
        doc = self.versions.get(path) or self.versions.get(os.path.realpath(path))
        if doc:
            return doc[1].split('\n')
        try:
            return textfile.read(path)[0].split('\n')
        except (OSError, ValueError):
            return []

    def locations(self, res):
        """[(path, row, column)] with columns in characters."""
        texts, out = {}, []
        for path, row, units in _locations(res):
            if units and path not in texts:
                texts[path] = self.lines(path)
            out.append((path, row, from_units(line_at(texts[path], row), units) if units else 0))
        return out

    # -------------------------------------------------------------- features
    def completion(self, path, row, col):
        res = self.request('textDocument/completion', self.pos(path, row, col), timeout=4)
        items = res.get('items', []) if isinstance(res, dict) else (res or [])
        return items

    def definition(self, path, row, col):
        res = self.request('textDocument/definition', self.pos(path, row, col), timeout=8)
        return self.locations(res)

    def references(self, path, row, col):
        p = self.pos(path, row, col)
        p['context'] = {'includeDeclaration': True}
        return self.locations(self.request('textDocument/references', p, timeout=20))

    def rename(self, path, row, col, new_name):
        p = self.pos(path, row, col)
        p['newName'] = new_name
        return self.request('textDocument/rename', p, timeout=30)

    def hover(self, path, row, col):
        res = self.request('textDocument/hover', self.pos(path, row, col), timeout=6)
        if not res:
            return ''
        c = res.get('contents')
        return _markup_text(c)

    def outline(self, path):
        """[(depth, name, detail, kind, row, column)] of the declarations in a file."""
        res = self.request('textDocument/documentSymbol', {'textDocument': {'uri': path_to_uri(path)}}, timeout=6) or []
        lines, out = self.lines(path), []

        def walk(symbols, depth):
            for s in symbols:
                rng = s.get('selectionRange') or s.get('range') or s.get('location', {}).get('range') or {}
                st = rng.get('start', {})
                row = st.get('line', 0)
                out.append((depth, s.get('name', ''), s.get('detail') or '', s.get('kind', 0), row,
                            from_units(line_at(lines, row), st.get('character', 0))))
                if s.get('kind') not in (6, 9, 12):            # variables inside functions are not part of the outline
                    walk(s.get('children') or [], depth + 1)
                else:
                    walk([c for c in s.get('children') or [] if c.get('kind') in (5, 6, 9, 10, 11, 12, 23)], depth + 1)
        walk(sorted(res, key=lambda s: ((s.get('range') or s.get('location', {}).get('range') or {}).get('start', {}).get('line', 0))), 0)
        return out

    def workspace_symbols(self, query, limit=300):
        """[(name, container, kind, path, row, column)]"""
        res = [s for s in self.request('workspace/symbol', {'query': query}, timeout=8) or [] if s.get('location', {}).get('uri')][:limit]
        return [(s.get('name', ''), s.get('containerName') or '', s.get('kind', 0)) + place
                for s, place in zip(res, self.locations([s['location'] for s in res]))]

    def signature_help(self, path, row, col):
        res = self.request('textDocument/signatureHelp', self.pos(path, row, col), timeout=4)
        if not res or not res.get('signatures'):
            return None
        return res

    def stop(self):
        self.stopped = True
        if self.proc and not self.dead:
            try:
                self.request('shutdown', None, timeout=2)
                self.notify('exit', None)
            except LspError:
                pass
        kill_tree(self.proc, force=True)
        self.dead = True


def _markup_text(c):
    if c is None:
        return ''
    if isinstance(c, str):
        return c
    if isinstance(c, dict):
        return c.get('value', '')
    if isinstance(c, list):
        return '\n\n'.join(_markup_text(x) for x in c)
    return str(c)


def _locations(res):
    if not res:
        return []
    if isinstance(res, dict):
        res = [res]
    out = []
    for loc in res:
        uri = loc.get('uri') or loc.get('targetUri')
        rng = loc.get('range') or loc.get('targetSelectionRange') or loc.get('targetRange') or {}
        st = rng.get('start', {})
        if uri:
            out.append((uri_to_path(uri), st.get('line', 0), st.get('character', 0)))
    return out


def workspace_edit_steps(edit):
    """WorkspaceEdit -> [('edit', path, edits) | ('create' | 'delete', path, options) | ('rename', old, new, options)] in order."""
    steps = [('edit', uri_to_path(uri), _edits(edits)) for uri, edits in ((edit or {}).get('changes') or {}).items()]
    changes = (edit or {}).get('documentChanges') or []
    if changes:                         # the newer form of the same edit
        steps = []
    for c in changes:
        kind, options = c.get('kind'), c.get('options') or {}
        if 'textDocument' in c:
            steps.append(('edit', uri_to_path(c['textDocument']['uri']), _edits(c.get('edits', []))))
        elif kind == 'rename':
            steps.append((kind, uri_to_path(c['oldUri']), uri_to_path(c['newUri']), options))
        elif kind in ('create', 'delete'):
            steps.append((kind, uri_to_path(c['uri']), options))
    return steps


def workspace_edit_changes(edit):
    """WorkspaceEdit -> {path: [(start_row, start_col, end_row, end_col, new_text)]}."""
    res = {}
    for uri, edits in (edit or {}).get('changes', {}).items():
        res.setdefault(uri_to_path(uri), []).extend(_edits(edits))
    for dc in (edit or {}).get('documentChanges', []) or []:
        if 'textDocument' in dc:
            res.setdefault(uri_to_path(dc['textDocument']['uri']), []).extend(_edits(dc.get('edits', [])))
    return res


def _edits(edits):
    out = []
    for e in edits:
        r = e['range']
        out.append((r['start']['line'], r['start']['character'], r['end']['line'], r['end']['character'], e['newText']))
    return out


def apply_text_edits(lines, edits):
    """Apply LSP text edits (non-overlapping, columns in UTF-16 units) to a list of lines, bottom-up."""
    for sr, sc, er, ec, text in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        while len(lines) <= max(sr, er):
            lines.append('')
        before = lines[sr][:from_units(lines[sr], sc)]
        after = lines[er][from_units(lines[er], ec):]
        new = (before + text + after).split('\n')
        lines[sr:er + 1] = new
    return lines


class LspManager:
    """One server per language per project, started on demand."""

    def __init__(self, app):
        self.app = app
        self.clients = {}
        self.tried = 0
        self.missing = set()
        self.crashes = {}           # language -> when its server ended by itself
        self.expected = {}          # language -> until when its server may appear (it is being installed)

    def crashed(self, client):
        """Start a server that ended by itself again -> whether it was; one that keeps ending stays off."""
        if self.clients.get(client.lang) is not client:
            return False
        now = time.time()
        recent = self.crashes[client.lang] = [t for t in self.crashes.get(client.lang, ()) if now - t < 300] + [now]
        if len(recent) > 3:
            return False
        del self.clients[client.lang]
        self.client(client.lang)
        return client.lang in self.clients

    def expect(self, lang):
        self.expected[lang] = time.time() + 600

    def client(self, lang, wait=0.0):
        if not lang or not self.app.project or not self.app.project.trusted or self.app.project.config.get('lsp') == 'off':
            return None
        c = self.clients.get(lang)
        if lang in self.expected and (c is None or c.dead) and time.time() - self.tried > 5:
            self.tried = time.time()
            self.missing.discard(lang)
            self.clients.pop(lang, None)
            c = None
            if time.time() > self.expected[lang]:
                del self.expected[lang]
        if c is None and lang not in self.missing:
            cmd = find_server(lang)
            if not cmd:
                self.missing.add(lang)
                return None
            jar = lombok.find_jar(self.app.project.compile_classpath()) if lang == 'java' else None
            if jar:
                cmd = cmd + ['--jvm-arg=-javaagent:' + jar]
            c = LspClient(self.app, lang, self.app.project.root, cmd)
            try:
                c.start()
            except LspError:
                self.missing.add(lang)
                return None
            self.clients[lang] = c
        if c is None or c.dead:
            return None
        if wait and not c.ready.wait(wait):
            return None
        return c if c.ready.is_set() else None

    def active(self, lang):
        c = self.clients.get(lang)
        return c is not None and not c.dead and c.ready.is_set()

    def sync_buffers(self):
        shown = {b.path for b in self.app.buffers}
        for c in list(self.clients.values()):           # closed, renamed and deleted files count as they are on disk
            for path in [p for p in list(c.versions) if p not in shown]:
                c.close_doc(path)
        for b in list(self.app.buffers):
            if b.path and b.lang:
                c = self.client(b.lang)
                if c is not None:
                    try:
                        c.sync(b.path, b.text())
                    except LspError:
                        pass

    def stop(self):
        for c in self.clients.values():
            threading.Thread(target=c.stop, daemon=True).start()
        self.clients = {}
        self.missing = set()
