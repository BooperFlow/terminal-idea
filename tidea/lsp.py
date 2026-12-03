"""Language Server Protocol client: clangd (C/C++), pylsp / pyright (Python), jdtls (Java, when installed)."""
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from urllib.parse import quote, unquote, urlparse

from . import lombok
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
# inlay hints and other per-server settings
INIT_OPTIONS = {
    'java': {'settings': {'java': {'inlayHints': {'parameterNames': {'enabled': 'literals'}}}}},
    'typescript': {'preferences': {'includeInlayParameterNameHints': 'literals', 'includeInlayVariableTypeHints': False}},
    'javascript': {'preferences': {'includeInlayParameterNameHints': 'literals'}},
    'go': {'hints': {'parameterNames': True, 'assignVariableTypes': False}},
}
SETTINGS = {
    'go': {'gopls': {'hints': {'parameterNames': True}}},
    'rust': {'rust-analyzer': {'inlayHints': {'parameterHints': {'enable': True}, 'typeHints': {'enable': True}}}},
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


def find_server(lang):
    for cmd in SERVERS.get(lang, []):
        if shutil.which(cmd[0]):
            return [shutil.which(cmd[0])] + cmd[1:]
    return None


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
                'workspaceFolders': [{'uri': path_to_uri(self.root), 'name': os.path.basename(self.root)}],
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
                    },
                    'workspace': {'workspaceEdit': {'documentChanges': True}, 'workspaceFolders': True,
                                  'applyEdit': True, 'executeCommand': {'dynamicRegistration': False},
                                  'configuration': True},
                }, 'initializationOptions': INIT_OPTIONS.get(self.lang, {})}, timeout=60)
            self.capabilities = (res or {}).get('capabilities', {})
            self.notify('initialized', {})
            self.ready.set()
        except LspError:
            self.dead = True

    # -------------------------------------------------------------- transport
    def _send(self, msg):
        data = json.dumps(msg, ensure_ascii=False).encode('utf-8')
        try:
            self.proc.stdin.write(b'Content-Length: %d\r\n\r\n' % len(data) + data)
            self.proc.stdin.flush()
        except (OSError, ValueError):
            self.dead = True
            raise LspError('%s is not running' % self.name)

    def _reader(self):
        f = self.proc.stdout
        while True:
            length = None
            while True:
                line = f.readline()
                if not line:
                    self.dead = True
                    for q in list(self.pending.values()):
                        q.put({'error': {'message': 'server exited'}})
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
                edit = msg.get('params', {}).get('edit')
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
        return {'textDocument': {'uri': path_to_uri(path)}, 'position': {'line': row, 'character': col}}

    # -------------------------------------------------------------- features
    def completion(self, path, row, col):
        res = self.request('textDocument/completion', self.pos(path, row, col), timeout=4)
        items = res.get('items', []) if isinstance(res, dict) else (res or [])
        return items

    def definition(self, path, row, col):
        res = self.request('textDocument/definition', self.pos(path, row, col), timeout=8)
        return _locations(res)

    def references(self, path, row, col):
        p = self.pos(path, row, col)
        p['context'] = {'includeDeclaration': True}
        return _locations(self.request('textDocument/references', p, timeout=20))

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

    def signature_help(self, path, row, col):
        res = self.request('textDocument/signatureHelp', self.pos(path, row, col), timeout=4)
        if not res or not res.get('signatures'):
            return None
        return res

    def stop(self):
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
    """Apply LSP text edits (non-overlapping) to a list of lines, bottom-up."""
    for sr, sc, er, ec, text in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        while len(lines) <= max(sr, er):
            lines.append('')
        before = lines[sr][:sc]
        after = lines[er][ec:]
        new = (before + text + after).split('\n')
        lines[sr:er + 1] = new
    return lines


class LspManager:
    """One server per language per project, started on demand."""

    def __init__(self, app):
        self.app = app
        self.clients = {}
        self.missing = set()

    def client(self, lang, wait=0.0):
        if not lang or not self.app.project or self.app.project.config.get('lsp') == 'off':
            return None
        c = self.clients.get(lang)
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
