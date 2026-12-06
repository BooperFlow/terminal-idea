"""Editor tests: Language servers and translations."""
from common import (Dir, check, json, keys, make_app, os, press, pump, screen_text, typed)


def server_tests():
    from tidea import lsp
    for line, col, units in (('abc', 2, 2), ('😀b', 1, 2), ('я😀😀x', 3, 5), ('😀', 5, 6), ('', 0, 0)):
        check('UTF-16 columns: %r' % line, lsp.from_units(line, units) == col and (col > len(line) or lsp.to_units(line, col) == units))
    check('edits after emoji', lsp.apply_text_edits(['"😀" a a'], [(0, 5, 0, 6, 'bb'), (0, 7, 0, 8, 'cc')]) == ['"😀" bb cc'],
          lsp.apply_text_edits(['"😀" a a'], [(0, 5, 0, 6, 'bb'), (0, 7, 0, 8, 'cc')]))

    d = Dir()
    d.write('main.rs', b'fn main() {}\n')
    d.write('deep.rs', b'struct A;\nimpl A {\n    const fn hidden_one() {}\n}\n')
    a = make_app(d.root, ['main.rs'])

    class Client:
        name, dead, lang = 'fake-server', False, 'rust'
        capabilities = {'documentSymbolProvider': True, 'workspaceSymbolProvider': True}
        asked = []

        def sync(self, path, text):
            pass

        def outline(self, path):
            return [(0, 'from_server', 'fn()', 12, 0, 3)]

        def workspace_symbols(self, query):
            self.asked.append(query)
            return [('hidden_one', 'A', 12, d.path('deep.rs'), 2, 13), ('main', '', 12, d.path('main.rs'), 0, 3), ('hidden_std', '', 12, '/usr/lib/x.rs', 0, 0)]
    a.lsp = lsp.LspManager(a)
    a.lsp.clients['rust'] = c = Client()
    c.ready = type('Ready', (), {'is_set': staticmethod(lambda: True), 'wait': staticmethod(lambda t: True)})
    a.file_structure()
    check('structure from the server', [(i.label, i.value) for i in a.popups.pop().items] == [('from_server', (0, 3))])
    a.show_structure = True
    typed(a, '// ')
    check('the structure window does not wait', 'from_server' in screen_text(a))
    c.dead = True
    a.buf.set_text('fn main() {}\n')
    a.file_structure()
    check('without the server: the own structure', [i.label for i in a.popups.pop().items] != ['from_server'])
    c.dead = False
    a.buf.set_text('fn main() {}\n')
    a.search_everywhere('Symbols')
    p = a.popups[-1]
    typed(a, 'hidden')
    check('symbols only the server knows', pump(a, lambda: p.view) and [(i.label, i.value) for i in p.view] == [('hidden_one', (d.path('deep.rs'), 2, 13))],
          [(i.label, i.value) for i in p.view])
    check('one question for a typed word', c.asked == ['hidden'], c.asked)
    for _ in 'hidden':
        keys(a, 'Backspace')
    typed(a, 'main')
    pump(a, lambda: c.asked[-1] == 'main')
    pump(a, lambda: False, 0.3)
    check('no symbol twice', [i.label for i in p.view] == ['main'], [i.label for i in p.view])
    keys(a, 'Esc')

    class App:
        project = a.project
        buffers = []
        failed = None
        post = staticmethod(lambda fn: fn())

        def lsp_failed(self, client):
            self.failed = client.name
    if os.name != 'nt':
        from tidea.lsp import path_to_uri as uri
        here = Dir()
        for name in ('old.rs', 'dead.rs', 'kept.rs'):
            here.write(name, name.encode())
        a2 = make_app(here.root, ['old.rs', 'dead.rs'])
        text = lambda new: [{'range': {'start': {'line': 0, 'character': 0}, 'end': {'line': 0, 'character': 0}}, 'newText': new}]  # noqa: E731
        n = a2.apply_workspace_edit({'documentChanges': [
            {'kind': 'create', 'uri': uri(here.path('sub/new.rs'))}, {'textDocument': {'uri': uri(here.path('sub/new.rs'))}, 'edits': text('mod x;')},
            {'kind': 'rename', 'oldUri': uri(here.path('old.rs')), 'newUri': uri(here.path('moved/to.rs'))},
            {'textDocument': {'uri': uri(here.path('moved/to.rs'))}, 'edits': text('// ')}, {'kind': 'delete', 'uri': uri(here.path('dead.rs'))}]})
        check('a server creates, renames and deletes files', n == 4 and here.read('sub/new.rs') == b'mod x;' and here.read('moved/to.rs') == b'old.rs' and
              [(b.path, b.text()) for b in a2.buffers] == [(here.path('moved/to.rs'), '// old.rs')] and not os.path.exists(here.path('dead.rs')),
              (n, [(b.path, b.text()) for b in a2.buffers], a2.status_text))
        check('a deleted file is in the local history', [open(s['file']).read() for s in a2.history.list(here.path('dead.rs'))] == ['dead.rs'])
        outside = Dir()
        outside.write('x.rs', b'mine')
        for change in ({'kind': 'delete', 'uri': uri(outside.path('x.rs'))}, {'kind': 'create', 'uri': uri(here.path('kept.rs'))},
                       {'kind': 'delete', 'uri': uri(here.path('sub'))}, {'kind': 'rename', 'oldUri': uri(here.path('kept.rs')), 'newUri': uri(outside.path('y.rs'))}):
            a2.apply_workspace_edit({'documentChanges': [change, {'textDocument': {'uri': uri(here.path('kept.rs'))}, 'edits': text('BAD')}]})
        check('refused steps stop the whole edit', outside.read('x.rs') == b'mine' and here.read('kept.rs') == b'kept.rs' and here.read('sub/new.rs') == b'mod x;')

        class Server:
            lang, name, dead, stopped = 'rust', 'fake', True, False
            versions = {}
        manager = a2.lsp = lsp.LspManager(a2)
        started = []
        manager.client = lambda lang, wait=0: started.append(lang) or manager.clients.setdefault(lang, Server())
        for _ in range(5):
            a2.lsp_crashed(manager.clients.setdefault('rust', Server()))
        check('a crashed server starts again, but not forever', len(started) == 3 and 'keeps stopping' in a2.status_text, (started, a2.status_text))
        a2.lsp = None
        app = App()
        c = lsp.LspClient(app, 'rust', d.root, ['false'])
        c.start()
        check('a server that exits at once is reported', pump(a, lambda: app.failed) and app.failed == 'false')
    a.lsp.clients.clear()
    a.lsp.missing.add('rust')
    real, lsp.install_command = lsp.install_command, lambda lang: 'install-it'
    ran = []
    a.run_in_terminal = ran.append
    try:
        a.install_language_server()
        check('the command is shown before it runs', 'install-it' in a.popups[-1].message and not ran)
        press(a, 'Install')
    finally:
        lsp.install_command = real
    check('installing a server', ran == ['install-it'] and 'rust' in a.lsp.expected)
    a.lsp.clients.clear()
    a.lsp = None


def _sign(seed, data, hash_algo=8):
    """A detached OpenPGP signature (version 4, EdDSA) of data, as gpg --detach-sign makes it: the tests need no gpg."""
    import hashlib
    from tidea import signature as sg

    def encode(pt):
        zi = pow(pt[2], sg._P - 2, sg._P)
        x, y = pt[0] * zi % sg._P, pt[1] * zi % sg._P
        return (y | ((x & 1) << 255)).to_bytes(32, 'little')
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], 'little')
    a &= (1 << 254) - 8
    a |= 1 << 254
    public = encode(sg._mul(a, sg._G))
    hashed = bytes([4, 0, 22, hash_algo]) + (6).to_bytes(2, 'big') + bytes([5, 2]) + (1765000000).to_bytes(4, 'big')
    digest = sg.HASHES[hash_algo](data + hashed + b'\x04\xff' + len(hashed).to_bytes(4, 'big')).digest()
    r = int.from_bytes(hashlib.sha512(h[32:] + digest).digest(), 'little') % sg._L
    R = encode(sg._mul(r, sg._G))
    s = (r + int.from_bytes(hashlib.sha512(R + public + digest).digest(), 'little') % sg._L * a) % sg._L
    mpi = lambda b: (len(b.lstrip(b'\0')) * 8 - (8 - b.lstrip(b'\0')[0].bit_length())).to_bytes(2, 'big') + b.lstrip(b'\0')
    body = hashed + (0).to_bytes(2, 'big') + digest[:2] + mpi(R) + mpi(s.to_bytes(32, 'little'))
    return public, bytes([0xC2, len(body)]) + body


def update_tests():
    """Updates are installed only when their checksums and version are signed by the release key."""
    import http.server
    import platform
    import threading
    from tidea import __version__, signature, updater
    major, minor, patch = updater.parse_version(__version__)
    newer, older = '%d.%d.%d' % (major, minor, patch + 1), '%d.%d.%d' % (major, minor, max(0, patch - 1)) if patch else '0.1.0'
    seed, other = b'k' * 32, b'o' * 32
    public, _ = _sign(seed, b'')
    check('updates: a signature made here is checked', signature.verify(b'abc', _sign(seed, b'abc')[1], public) and
          signature.verify(b'abc', _sign(seed, b'abc', 10)[1], public))
    d = Dir()
    arch = {'arm64': 'aarch64', 'amd64': 'x86_64'}.get(platform.machine().lower(), platform.machine().lower())
    if os.name == 'nt':                 # Windows downloads the setup, which runs when the IDE ends
        import tempfile
        image = 'TerminalIDEA-Setup-x64.exe'
        target = os.path.join(tempfile.gettempdir(), image)
    else:
        image = 'Terminal_IDEA-%s.AppImage' % arch
        target = d.path('old/Terminal_IDEA.AppImage')
    d.write('web/' + image, b'the new version')
    running = d.path('old/Terminal_IDEA.AppImage')
    d.write('old/Terminal_IDEA.AppImage', b'the old version')

    def installed():
        with open(target, 'rb') as f:
            return f.read()

    class Web(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=d.path('web'), **k)

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Web)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = 'http://127.0.0.1:%d/' % server.server_address[1]

    def release(version, signed=True, key=seed, content=b'the new version', sums_name=image):
        import hashlib
        sums = ('# version %s\n%s  %s\n' % (version, hashlib.sha256(content).hexdigest(), sums_name)).encode()
        d.write('web/UPDATES.sha256', sums)
        d.write('web/UPDATES.sha256.sig', _sign(key, sums)[1])
        assets = [image, 'UPDATES.sha256'] + (['UPDATES.sha256.sig'] if signed else [])
        d.write('web/api.json', json.dumps({'tag_name': 'v' + version, 'assets': [
            {'name': n, 'browser_download_url': base + n, 'size': os.path.getsize(d.path('web/' + n))} for n in assets]}).encode())

    def install():
        with open(target, 'wb') as f:
            f.write(b'the old version')
        try:
            updater.download_and_install(updater.fetch_latest(timeout=10), timeout=10)
            return 'installed'
        except RuntimeError as e:
            return str(e)
    keep = (updater.API_LATEST, signature.RELEASE_KEY, os.environ.get('APPIMAGE'), updater.can_install)
    updater.API_LATEST, signature.RELEASE_KEY = base + 'api.json', public
    os.environ['APPIMAGE'] = running
    updater.can_install = lambda: (True, '')
    try:
        release(newer)
        check('updates: a signed newer release is installed', install() == 'installed' and installed() == b'the new version')
        release(newer, signed=False)
        got = install()
        check('updates: an unsigned release is not', 'not signed' in got and installed() == b'the old version', got)
        release(newer, key=other)
        got = install()
        check('updates: nor one signed by another key', 'not installed' in got and installed() == b'the old version', got)
        release(older)
        got = install()
        check('updates: nor an old release under a new name', 'not newer' in got and installed() == b'the old version', got)
        release(newer, content=b'another file')
        got = install()
        check('updates: nor a file that is not the signed one', 'checksum mismatch' in got and installed() == b'the old version', got)
        release(newer)
        sums = d.read('web/UPDATES.sha256')
        d.write('web/UPDATES.sha256', sums.replace(newer.encode(), b'99.0.0'))           # a newer version written in by hand
        got = install()
        check('updates: nor changed checksums', 'not installed' in got and installed() == b'the old version', got)
        left = [x for x in os.listdir(os.path.dirname(target)) if x.startswith('.' + os.path.basename(target))]
        check('updates: nothing is left next to the program', not left, left)
    finally:
        updater.API_LATEST, signature.RELEASE_KEY, appimage, updater.can_install = keep
        updater.pending_installer = None            # Windows: the test's setup is not run when the tests end
        if os.name == 'nt' and os.path.exists(target):
            os.remove(target)
        if appimage is None:
            os.environ.pop('APPIMAGE', None)
        else:
            os.environ['APPIMAGE'] = appimage
        server.shutdown()
