"""Editor tests: Editing: files, encodings, undo, Vim, project tree, search, big files, settings."""
from common import (Buffer, Dir, FAKE_PYTEST_RUN, HOME, VIM, check, idle, json, keys, make_app, os, press, pump, random, re,
                    screen_text, shutil, stat, subprocess, sys, tempfile, textfile, time, typed)


def format_tests():
    d = Dir()
    cases = {'utf-8': 'Привет\n'.encode(), 'windows-1251': 'Привет, мир\r\n'.encode('cp1251'), 'latin': 'caf\xe9 stra\xdfe\n'.encode('cp1252'),
             'BOM': b'\xef\xbb\xbfhi\n', 'empty': b'', 'only a BOM': b'\xef\xbb\xbf', 'no newline at the end': b'a\nb', 'CR only': b'a\rb\r',
             'mixed endings': b'a\r\nb\nc\rd', 'blank lines': b'\n\r\n\n\n', 'undefined bytes': bytes(range(1, 256))}
    for name, data in cases.items():
        b = Buffer.load(d.write('f.txt', data))
        b.touch()
        b.save()
        check('unchanged bytes: ' + name, d.read('f.txt') == data, d.read('f.txt'))
    rnd = random.Random(1)
    bad = None
    for _ in range(1500):
        data = bytes(rnd.choice([10, 13, 13, 10, 32, 65, 0xd0, 0x9f, 0xe9, 0xef, 0xbb, 0xbf, rnd.randrange(1, 256)]) for _ in range(rnd.randrange(0, 30)))
        text, fmt = textfile.parse(data)
        if fmt.encode(text.split('\n'))[0] != data:
            bad = data
    check('unchanged bytes: random files', bad is None, bad)
    check('Russian and western text are told apart', textfile.decode_bytes('Класс'.encode('cp1251')) == ('Класс', 'windows-1251')
          and textfile.decode_bytes(b'caf\xe9') == ('caf\xe9', 'windows-1252'))

    b = Buffer.load(d.write('m.txt', b'a\r\nb\nc\r\nd\n'))
    b.lines[1:2] = ['b2', 'new']
    b.changed(1)
    b.save()
    check('mixed endings: untouched lines keep theirs', d.read('m.txt').startswith(b'a\r\nb2') and d.read('m.txt').endswith(b'c\r\nd\n'), d.read('m.txt'))
    b = Buffer.load(d.write('m.txt', b'a\r\nb\nc'))
    b.set_text('')
    b.save()
    check('mixed endings: deleting everything', d.read('m.txt') == b'', d.read('m.txt'))

    b = Buffer.load(d.write('r.txt', 'Мир\n'.encode('cp1251')))
    b.lines[0] += ' → 日本'
    b.changed(0)
    b.save()
    check('characters the encoding cannot store: saved as UTF-8', d.read('r.txt') == 'Мир → 日本\n'.encode() and b.encoding == 'utf-8')
    b = Buffer.load(d.write('crlf.txt', b'a\r\nb\r\n'))
    d.write('crlf.txt', b'a\nb\n')
    b.reload()
    b.touch()
    b.save()
    check('reload takes over the new line endings', d.read('crlf.txt') == b'a\nb\n', d.read('crlf.txt'))

    if os.name != 'nt':
        p = d.write('x.sh', b'#!/bin/sh\n')
        os.chmod(p, 0o755)
        b = Buffer.load(p)
        b.touch()
        b.save()
        check('file mode is kept', stat.S_IMODE(os.stat(p).st_mode) == 0o755)
        os.link(p, d.path('hard.sh'))
        os.symlink(p, d.path('soft.sh'))
        b = Buffer.load(d.path('soft.sh'))
        b.lines[0] = 'new'
        b.changed(0)
        b.save()
        check('hard and symbolic links survive', d.read('hard.sh') == b'new\n' and os.path.islink(d.path('soft.sh')), d.read('hard.sh'))
        if os.getuid():
            os.chmod(p, 0o444)
            b.lines[0] = 'x'
            b.changed(0)
            try:
                b.save()
                ok = False
            except PermissionError:
                ok = True
            check('read-only files are refused', ok and b.modified and d.read('x.sh') == b'new\n')
            os.mkdir(d.path('ro'))
            p = d.write('ro/f.txt', b'1')
            os.chmod(d.path('ro'), 0o555)
            b = Buffer.load(p)
            b.lines[0] = '2'
            b.changed(0)
            b.save()
            os.chmod(d.path('ro'), 0o755)
            check('writable file in a read-only folder', d.read('ro/f.txt') == b'2')
    check('no temporary files are left', not [f for f in os.listdir(d.root) if 'tidea-tmp' in f])


def conflict_tests():
    d = Dir()
    d.write('a.txt', b'one\n')
    a = make_app(d.root, ['a.txt'])
    b = a.buf
    check('the editor shows the file', 'one' in screen_text(a))
    typed(a, 'X')
    idle(a)
    check('autosave saves edits', d.read('a.txt') == b'Xone\n' and not b.modified)

    typed(a, 'Y')
    d.write('a.txt', b'other program\n')
    idle(a)                                     # before the change was noticed
    check('autosave does not overwrite another program', d.read('a.txt') == b'other program\n' and b.modified and b.conflict)
    check('autosave opens no dialog while you type', not a.popups)
    check('the edits are in the recovery file', b.path and os.path.exists(a._recovery_file(b.path)))
    check('the status bar shows the conflict', 'changed on disk' in screen_text(a))
    a.focus_lost()
    check('losing the focus does not overwrite either', d.read('a.txt') == b'other program\n')
    keys(a, 'C-s')
    keys_before = len(a.popups)
    a.save_all()
    check('Ctrl+S asks once', keys_before == 1 and len(a.popups) == 1 and 'changed on disk' in screen_text(a), a.popups)
    press(a, 'Keep')
    check('keep my edits', d.read('a.txt') == b'XYone\n' and not b.modified and not b.conflict, d.read('a.txt'))
    check('the overwritten version is in Local History', any(a.history.read(s) == 'other program\n' for s in a.history.list(b.path)))

    typed(a, 'Z')
    d.write('a.txt', b'theirs\n')
    os.utime(b.path, (1, 1))
    a.check_external_changes()
    check('a change on disk keeps unsaved edits', b.conflict and b.lines[0] == 'XYZone')
    keys(a, 'C-s')
    press(a, 'Show')
    check('difference with the disk', 'theirs' in screen_text(a))
    a.popups.clear()
    a.save_all()
    press(a, 'Load')
    check('load from disk', b.lines == ['theirs', ''] and not b.modified and not b.conflict)
    b.undo()
    check('undo brings the edits back', b.lines[0] == 'XYZone' and b.modified)
    b.redo()
    d.write('a.txt', b'theirs 2\n')
    os.utime(b.path, (2, 2))
    a.check_external_changes()
    check('an unedited file follows the disk', b.lines[0] == 'theirs 2' and not b.modified, b.lines)
    version = b.version
    os.utime(b.path, (3, 3))
    a.check_external_changes()
    check('touching a file does not reload it', b.version == version)
    typed(a, 'Q')
    d.write('a.txt', b'Qtheirs 2\n' if b.lines[0].startswith('Q') else ('\n'.join(b.lines)).encode())
    check('the same change on disk is no conflict', a.save_buffer(b) and not a.popups)
    typed(a, 'W')
    os.remove(b.path)
    check('a deleted file is written again', a.save_buffer(b) and os.path.exists(b.path))

    typed(a, 'V')
    d.write('a.txt', b'again\n')
    n = len(a.buffers)
    a.close_tab(a.cur)
    press(a, 'Save')
    check('closing a tab: not closed when it cannot be saved', len(a.buffers) == n and d.read('a.txt') == b'again\n')
    a.popups.clear()
    a.action_exit()
    press(a, 'Save All')
    check('exit: stays open when a file cannot be saved', not a.quit)
    a.popups.clear()
    root = a.project.root
    a.open_project(tempfile.mkdtemp(dir=HOME))
    check('another project: not opened over unsaved edits', a.project.root == root and a.buffers[:1] == [b])
    a.popups.clear()
    a.close_tab(a.cur)
    press(a, "Don't")
    check("closing a tab: Don't Save", b not in a.buffers and not os.path.exists(a._recovery_file(b.path)))


def recovery_tests():
    d = Dir()
    a_txt, gone, ru = d.write('a.txt', b'old'), d.path('sub/gone.txt'), d.write('ru.txt', 'Мир\r\n'.encode('cp1251'))
    a = make_app(d.root)
    os.makedirs(a._recovery_dir(), exist_ok=True)
    for p, text in ((a_txt, 'edited'), (gone, 'precious'), (ru, 'Мир\nи труд')):
        with open(a._recovery_file(p), 'w') as f:
            json.dump({'path': p, 'time': 0, 'text': text}, f)
    with open(os.path.join(a._recovery_dir(), 'broken.json'), 'w') as f:
        f.write('{"path')
    a.check_recovery()
    check('recovery is offered', len(a.popups) == 1)
    press(a, 'Recover')
    texts = {b.name: b.text() for b in a.buffers}
    check('recovered: edited, deleted and windows-1251 files', texts == {'a.txt': 'edited', 'gone.txt': 'precious', 'ru.txt': 'Мир\nи труд'}, texts)
    a.save_all()
    check('recovered files are saved in their format', d.read('ru.txt') == 'Мир\r\nи труд'.encode('cp1251') and d.read('sub/gone.txt') == b'precious')
    a.check_recovery()
    check('nothing left to recover', not a.popups, a.popups)


def project_edit_tests():
    """Edits of files that are not open in the editor."""
    d = Dir()
    ru = '// Привет Main\r\nclass Use { Main m; }\r\n'
    d.write('Main.java', b'class Main {}\n')
    d.write('Use.java', ru.encode('cp1251'))
    a = make_app(d.root, ['Main.java'])
    a.rename_class('Main', 'App')
    check('renaming a class keeps encoding and line endings', d.read('Use.java') in
          (ru.replace('Main m', 'App m').encode('cp1251'), ru.replace('Main', 'App').encode('cp1251')), d.read('Use.java'))
    d.write('Use.java', ru.encode('cp1251'))
    rx = a._fip_regex('Привет', 'match case')
    a._fip_search('Привет', rx, 'Пока', '*.java', 'match case')
    a.fip_apply()
    check('replace in files finds and keeps windows-1251', d.read('Use.java') == ru.replace('Привет', 'Пока').encode('cp1251'), d.read('Use.java'))
    a.apply_workspace_edit({'changes': {'file://' + d.path('Use.java'): [
        {'range': {'start': {'line': 0, 'character': 0}, 'end': {'line': 0, 'character': 2}}, 'newText': '///'}]}}) if os.name != 'nt' else None
    check('language server edits keep the format', os.name == 'nt' or d.read('Use.java').startswith('/// Пока'.encode('cp1251')), d.read('Use.java'))

    before = d.read('Use.java')
    d.write('Use.java', b'rewritten\n')
    a.claude_review_offer({d.path('Use.java'): before})
    a.popups.clear()
    a.claude_revert(d.path('Use.java'))
    check("reverting Claude's edit restores the bytes", d.read('Use.java') == before)

    b = a.open_file(d.path('Use.java'))
    a.encoding_popup()
    p = a.popups.pop()
    p.on_select(next(i for i in p.items if i.value == ('enc', 'utf-8', False)))
    check('convert to UTF-8', d.read('Use.java') == before.decode('cp1251').encode(), d.read('Use.java'))
    p.on_select(next(i for i in p.items if i.value == ('eol', '\n')))
    check('convert to LF', b'\r' not in d.read('Use.java'))
    p.on_select(next(i for i in p.items if i.value == ('enc', 'koi8-r', False)))
    b.reload()
    check('a chosen encoding survives reload', b.encoding == 'koi8-r' and 'Пока' in b.lines[0], b.lines[0])


def git_encoding_tests():
    if not shutil.which('git'):
        return
    from tidea.git import Git
    d = Dir()
    text = 'Привет\n' + 'x\n' * 12 + 'конец\n'
    p = d.write('r.txt', text.encode('cp1251'))

    def git(*args):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'core.autocrlf=false'] + list(args), cwd=d.root,
                              capture_output=True)
    git('init', '-q')
    git('config', 'user.name', 't')
    git('config', 'user.email', 't@t')
    git('config', 'core.autocrlf', 'false')
    git('add', '.')
    git('commit', '-qm', '1')
    g = Git(d.root)
    marks, dels = g.line_changes(p, text.split('\n'))
    check('git marks: windows-1251 file is unchanged', not marks and not dels, (marks, dels))
    d.write('r.txt', text.replace('Привет', 'Приветик').replace('конец', 'финиш').encode('cp1251'))
    a = make_app(d.root)
    rc, out, err = a._commit_partial(g, [p], {p: [0]}, 'part', False)
    check('partial commit keeps windows-1251', rc == 0 and git('show', 'HEAD:r.txt').stdout == text.replace('Привет', 'Приветик').encode('cp1251'),
          (rc, err, git('show', 'HEAD:r.txt').stdout))


def undo_tests():
    d = Dir()
    d.write('redo.txt', b'')
    a = make_app(d.root, ['redo.txt'])
    typed(a, 'abc')
    keys(a, 'C-z', 'M-S-z')
    check('Alt+Shift+Z is redo', a.buf.lines == ['abc'], a.buf.lines)
    d = Dir()
    d.write('p.py', b'a=1\nb=2\nc=3\n')
    a = make_app(d.root, ['p.py'])
    b = a.buf
    a.breakpoints[b.path] = {2: ''}
    keys(a, 'Enter')
    moved = dict(a.breakpoints[b.path])
    keys(a, 'C-z')
    back = dict(a.breakpoints[b.path])
    keys(a, 'C-S-z')
    check('breakpoints follow undo and redo', (moved, back, a.breakpoints[b.path]) == ({3: ''}, {2: ''}, {3: ''}), (moved, back, a.breakpoints[b.path]))
    b.set_text('foo\nfoo\nfoo')
    b.row = b.col = 0
    keys(a, 'M-j', 'M-j', 'M-j')
    typed(a, 'abcdefgh')
    check('several carets type together', b.lines == ['abcdefgh'] * 3, b.lines)
    for _ in range(8):
        keys(a, 'C-z')
    typed(a, 'Z')
    check('typing after undo with several carets', ''.join(b.lines).count('Z') == 1, b.lines)
    b.set_text('')
    typed(a, 'ab')
    a.save_all()
    typed(a, 'c')
    keys(a, 'C-z')
    check('undo stops at the saved text', b.text() == 'ab' and not b.modified, b.lines)

    ops = ['Enter', 'Backspace', 'Del', 'Tab', 'S-Tab', 'C-Backspace', 'C-Del', 'C-d', 'C-y', 'C-/', 'M-S-Up', 'M-S-Down', 'C-w', 'Up', 'Down',
           'Left', 'Right', 'Home', 'End', 'S-Up', 'S-Down', 'S-Left', 'S-Right', 'C-Left', 'C-Right', 'C-S-Right', 'C-Home', 'C-End', 'C-a', 'PgDn',
           'M-j', 'M-S-j', 'C-M-S-j', 'M--', 'M-=', 'C-x', 'C-c', 'C-v', 'C-z', 'C-S-z', 'Esc', '(', '"', '{', '}', ' ', 'я', 'x', ('Paste', 'p\nq'), ('Paste', 'zz')]
    start = 'def f(a):\n    if a:\n        return "x"\n\n\tb = [1, 2]\n'
    rnd = random.Random(7)
    for lang in ('py', 'java', 'txt', 'json'):
        d.write('t.' + lang, start.encode())
        b = a.open_file(d.path('t.' + lang))
        problem = None
        for run in range(40):
            b.set_text(start)
            b.undo_stack, b.redo_stack, b.carets, b.folds, b.row, b.col, b.last_kind = [], [], [], {}, 0, 0, None
            log = []
            try:
                for _ in range(60):
                    k = rnd.choice(ops)
                    log.append(k)
                    a.editor_key(k)
                    if not (0 <= b.row < len(b.lines) and 0 <= b.col <= len(b.lines[b.row])) or any('\n' in l for l in b.lines):
                        raise AssertionError('caret %d:%d' % (b.row, b.col))
                a.draw()
                end = list(b.lines)
                while b.redo():
                    end = list(b.lines)
                steps = 0
                while b.undo():
                    steps += 1
                if b.text() != start:
                    raise AssertionError('undo: %r' % b.text())
                while b.redo():
                    pass
                if b.lines != end:
                    raise AssertionError('redo')
            except Exception as e:  # noqa: BLE001
                problem = (repr(e), log)
                break
        check('random editing, undo and redo (.%s)' % lang, problem is None, problem)
        a.popups.clear()


def markup_tests():
    from tidea import markup
    from tidea.highlight import tokenize

    def kinds(syntax, text):
        out, state = [], 0
        for line in text.split('\n'):
            toks, state = tokenize(line, state, syntax)
            out += [(line[a:z], k) for a, z, k in toks]
        return out

    for syntax, text, want in [
        ('json', '{"a\\"b": "v", "n": -1.5e3, "t": true} // c', [('"v"', 'string'), ('-1.5e3', 'number'), ('true', 'keyword'), ('// c', 'comment')]),
        ('yaml', 'on: {tags: [\'v*\']}\nrun: |\n  a: b # text\n\n  x\nnext: no # c\nurl: http://x/#y', [
            ('tags', 'field'), ("'v*'", 'string'), ('a: b # text', 'string'), ('x', 'string'), ('next', 'field'), ('no', 'keyword'), ('# c', 'comment'),
            ('http://x/#y', 'ident')]),
        ('toml', '[a.b]\nx = """p\nq = 1"""\ny = [1, "#"] # c', [('[a.b]', 'keyword'), ('q = 1"""', 'string'), ('"#"', 'string'), ('# c', 'comment')]),
        ('ini', "; c\n[s]\nname = it's", [('; c', 'comment'), ('[s]', 'keyword'), ("it's", 'string')]),
        ('css', 'a:hover, .b > #c { color: #fff; width: 2px }\n/* x\ny */', [('hover', 'keyword'), ('.b', 'method_decl'), ('#c', 'constant'), ('color', 'field'),
                                                                         ('#fff', 'number'), ('y */', 'comment')]),
        ('html', '<a href="x\ny">T&amp;</a><!-- c\nd --><script>let s = "</b>"\n</script><p>', [
            ('<a', 'keyword'), ('href', 'field'), ('&amp;', 'escape'), ('d -->', 'comment'), ('let', 'keyword'), ('</script', 'keyword'), ('<p', 'keyword')]),
        ('text', "don't", []),
    ]:
        got = kinds(syntax, text)
        missing = [w for w in want if w not in got]
        check('%s colors' % syntax, not missing and (want or not got), (missing, got))
    check('syntax by file name', [markup.syntax_of(n) for n in ('a/X.JSON', 'pom.xml', 'Cargo.lock', '.env', 'a.py', None)] ==
          ['json', 'html', 'toml', 'ini', None, None])
    rnd = random.Random(5)
    alphabet = list('ab01 \t:#-"\'\\\\{}[]()<>/=&*!|?%.,;@$é') + ['/*', '*/', '<!--', '-->', '<script>', '</script>', '"""', "\'\'\'", '<style>', 'url(', '|', '---']
    bad = None
    for syntax in markup.TOKENIZERS:
        for _ in range(3000):
            state = 0
            for _ in range(3):
                line = ''.join(rnd.choice(alphabet) for _ in range(rnd.randrange(14)))
                toks, state = tokenize(line, state, syntax)
                ends = [0] + [x for t in toks for x in t[:2]]
                if ends != sorted(ends) or ends[-1] > len(line):
                    bad = (syntax, line, toks)
    check('tokens are ordered and inside the line', bad is None, bad)
    d = Dir()
    d.write('p.html', b'<p>\n  <b>x</b>\n')
    a = make_app(d.root, ['p.html'])
    b = a.buf
    b.row = 1
    keys(a, 'C-/')
    once = b.lines[1]
    b.row = 1
    keys(a, 'C-/')
    check('comments in HTML', (once, b.lines[1]) == ('  <!-- <b>x</b> -->', '  <b>x</b>'), (once, b.lines[1]))


def vim_tests():
    d = Dir()
    d.write('a.txt', b'x')
    d.write('b.txt', b'second\n')
    a = make_app(d.root, ['a.txt'])
    a.toggle_vim()
    b = a.buf
    bad = []
    for text, seq, want in VIM:
        before = text.replace('|', '')
        b.set_text(before)
        head = text[:text.index('|')]
        b.row, b.col, b.anchor = head.count('\n'), len(head) - head.rfind('\n') - 1, None
        a.vim, a.popups, a.findbar = None, [], None
        b.undo_stack, b.redo_stack, b.last_kind = [], [], None
        for ch in seq:
            keys(a, {'^': 'Esc', '\n': 'Enter', '¤': 'C-v'}.get(ch, ch))
        got = list(b.lines)
        got[b.row] = got[b.row][:b.col] + '|' + got[b.row][b.col:]
        if '\n'.join(got) != want:
            bad.append((text, seq, want, '\n'.join(got)))
        while b.undo():
            pass
        if b.text() != before:
            bad.append((text, seq, 'undo', b.text()))
    check('Vim commands (%d)' % len(VIM), not bad, bad)

    b.set_text('one two')
    b.row = b.col = 0
    b.undo_stack = []
    a.vim = None
    keys(a, 'c', 'w')
    check('the status bar shows the mode', 'INSERT' in screen_text(a) and not a.screen.block_cursor)
    typed(a, 'new text')
    keys(a, 'Backspace', 'Esc')
    check('a whole insertion is one undo step', b.text() == 'new tex two' and len(b.undo_stack) == 1, (b.text(), len(b.undo_stack)))
    screen_text(a)
    check('block cursor in normal mode', a.screen.block_cursor)
    keys(a, 'C-s')
    check('IDE shortcuts still work', not b.modified and d.read('a.txt') == b'new tex two')
    keys(a, 'd', 'C-n', 'w')
    a.popups.clear()
    check('an IDE shortcut cancels a half-typed command', b.text() == 'new tex two', b.text())
    b.anchor, b.row, b.col = (0, 0), 0, 3             # selected with the mouse
    keys(a, 'd')
    check('operators work on a mouse selection', b.text() == ' tex two', b.text())
    typed(a, ':w')
    keys(a, 'Enter')
    check(':w', d.read('a.txt') == b' tex two')
    typed(a, ':e b.txt')
    keys(a, 'Enter')
    check(':e opens a file', a.buf.name == 'b.txt')
    typed(a, 'x:q')
    keys(a, 'Enter')
    check(':q asks about unsaved changes', len(a.popups) == 1 and a.buf.name == 'b.txt')
    a.popups.clear()
    typed(a, ':q!')
    keys(a, 'Enter')
    check(':q! closes without saving', a.buf is b and d.read('b.txt') == b'second\n')
    a.toggle_vim()
    typed(a, 'dd')
    check('Vim mode off: letters are typed', 'dd' in b.text())


def rebase_tests():
    if not shutil.which('git'):
        return
    from tidea.rebase import RebasePopup
    d = Dir()

    def git(*args):
        return subprocess.run(['git'] + list(args), cwd=d.root, capture_output=True, encoding='utf-8').stdout.strip()
    git('init', '-q')
    for k, v in (('user.name', 't'), ('user.email', 't@t'), ('core.autocrlf', 'false'), ('commit.gpgsign', 'false')):
        git('config', k, v)

    def commit(name, message):
        d.write(name, message.encode())
        git('add', '.')
        git('commit', '-qm', message)

    def subjects():
        return git('log', '--format=%s').split('\n')
    for n in 'abcde':
        commit(n + '.txt', n)
    a = make_app(d.root)
    a.git_refresh = lambda: None

    def rebase(*seq):
        a.popups.clear()
        a.rebase.git_interactive_rebase()
        check('the rebase window opens', isinstance(a.popups[-1], RebasePopup) and 'Interactive' in screen_text(a))
        for k in seq:
            if len(k) > 1 and k[0] == '=':
                typed(a, k[1:])
            else:
                keys(a, k)
    rebase('Enter')
    check('nothing to rebase', a.popups and 'Nothing' in a.popups[-1].error)
    rebase('M-Down', 'Enter')
    check('reorder', subjects() == ['d', 'e', 'c', 'b', 'a'], subjects())
    d.write('a.txt', b'dirty')
    rebase('Down', 'Down', 'd', 'Enter')
    check('drop, with uncommitted changes', subjects() == ['d', 'e', 'b', 'a'] and d.read('a.txt') == b'dirty' and not os.path.exists(d.path('c.txt')), subjects())
    git('checkout', '-q', 'a.txt')
    rebase('r', 'End', '= "$x" \'#1\' нов', 'Enter', 'Enter')
    check('reword', subjects()[0] == 'd "$x" \'#1\' нов', subjects())
    git('commit', '-q', '--amend', '-m', '#7 hash')
    rebase('s', 'Enter')
    check('squash keeps both messages', git('log', '-1', '--format=%B') == 'e\n\n#7 hash' and len(subjects()) == 3, git('log', '-1', '--format=%B'))
    rebase('End', 's', 'Enter')
    check('the oldest commit cannot be squashed', 'oldest' in a.popups[-1].error)
    rebase('End', 'r', 'C-u', '=root', 'Enter', 'Enter')
    check('reword the first commit of the repository', subjects()[-1] == 'root', subjects())
    rebase('End', 'Up', 'f', 'Enter')
    check('fixup into the first commit', subjects() == ['e', 'root'], subjects())

    commit('x.txt', 'one')
    commit('x.txt', 'two')
    head = git('rev-parse', 'HEAD')
    rebase('M-Down', 'Enter')
    check('a conflict stops the rebase', a.popups and a.popups[-1].title == 'Rebase in progress', a.status_text)
    press(a, 'Abort')
    check('abort restores the branch', git('rev-parse', 'HEAD') == head and not a.rebase.rebase_in_progress(a.git))
    rebase('M-Down', 'Enter')
    for _ in range(4):
        if not a.rebase.rebase_in_progress(a.git):
            break
        d.write('x.txt', b'merged %d' % _)
        git('add', '.')
        a.popups.clear()
        a.rebase.git_interactive_rebase()
        press(a, 'Continue')
    check('continue after resolving', not a.rebase.rebase_in_progress(a.git) and subjects()[:2] == ['one', 'two'], subjects())
    git('checkout', '-q', '-b', 'side', 'HEAD~1')
    commit('s.txt', 's')
    git('checkout', '-q', '-')
    git('merge', '-q', '--no-edit', 'side')
    a.popups.clear()
    a.rebase.git_interactive_rebase()
    check('merges are not flattened', not a.popups and 'merge' in a.status_text)


def speed_tests():
    from tidea import refactor
    from tidea.codeinsight import Item
    from tidea.usages import unused_spans
    check('a function declared three times', refactor.function_params_index(['def f(a):', 'def f(a, b):', 'def f(c):', 'def g(x):'], 'python') == {'g': ['x']})
    d = Dir()
    d.write('Two.java', b'class A { public static void main(String[] a) {} }\nclass A { public static void main(String[] a) {} }\n')
    a = make_app(d.root)
    a.refresh_index(force=True)
    check('the same class twice in a file', len(a.project.main_classes()) == 2)

    src = open(os.path.join(os.path.dirname(textfile.__file__), 'features.py'), encoding='utf-8').read()
    d = Dir()
    d.write('big.py', ('def unused_first():\n    pass\n' + src * 3 + '\ndef unused_last():\n    pass\n').encode())
    a = make_app(d.root, ['big.py'])
    b = a.buf
    fresh = lambda: unused_spans(b, a.usage_counts, b.diags)  # noqa: E731
    flat = lambda: sorted((r, s, e) for r, v in b.overlays['unused']['value'].items() for s, e, _ in v)  # noqa: E731
    check('decorations appear in the background', pump(a, lambda: b.overlays['unused']['key'] and not a.overlay_wait) and flat() == sorted(fresh()) and flat())
    b.move_to(2000, 0)
    before = flat()
    times = []
    busy = hasattr(os, 'getloadavg') and os.getloadavg()[0] > (os.cpu_count() or 1)      # with other work: only what a key costs itself
    clock = time.thread_time if busy else time.time
    for ch in 'abcdefghij':
        t = clock()
        keys(a, ch)
        a.draw()
        times.append(clock() - t)
    times.sort()
    check('typing in a file of %d lines is fast' % len(b.lines), times[5] < 0.3, times)
    check('no analysis while typing', flat() == before)
    keys(a, 'Enter', 'Enter')
    check('decorations move with their lines', flat() == [(r + 2 if r > 2000 else r, s, e) for r, s, e in before])
    check('and are brought up to date after a pause', pump(a, lambda: b.overlays['unused']['key'] and b.overlays['unused']['key'][0] == b.version)
          and flat() == sorted(fresh()))

    rnd = random.Random(4)
    problem = None
    for _ in range(300):                # nesting depths are updated from the edited line on
        r = rnd.randrange(len(b.lines))
        b.move_to(r, rnd.randrange(len(b.lines[r]) + 1))
        b.insert(rnd.choice(['(', ')', '{', '}', '"', '"""', '#', '\n', 'x', 'y = [1]\n'])) if rnd.random() < 0.8 else b.delete_lines()
        got = list(a.bracket_depths(b))
        b._bd = None
        if got != a.bracket_depths(b):
            problem = r
            break
    check('bracket depths after random edits', problem is None, problem)

    class Intel:                        # suggestions: every word of the text
        calls, loaded, loading = 0, True, False
        warm_up = staticmethod(lambda buf: None)

        def complete(self, buf, explicit):
            self.calls += 1
            time.sleep(0.05)
            line = buf.lines[buf.row][:buf.col]
            start = len(line.rstrip('abcdefghijklmnopqrstuvwxyz_'))
            items = [Item(w, 'var') for w in ('alpha', 'alphabet', 'beta') if w.startswith(line[start:])]
            for it in items:
                it.score = 10000
            return (start, items) if items else None
    d.write('s.py', b'')
    b = a.open_file(d.path('s.py'))
    a.intel = Intel()
    a.lsp_for = lambda b, wait=0: None
    typed(a, 'al')
    check('typing does not wait for suggestions', a.completion is None and a.intel.calls == 0)
    a.completion_tick()
    check('suggestions arrive', pump(a, lambda: a.completion) and [i.label for i in a.completion.items] == ['alpha', 'alphabet'])
    typed(a, 'phab')
    check('the list follows the typed text at once', [i.label for i in a.completion.items] == ['alphabet'])
    keys(a, 'Tab')
    check('accepting a suggestion', b.text() == 'alphabet' and not a.completion, b.text())
    typed(a, ' al')
    a.completion_tick()
    keys(a, 'Esc')
    pump(a, lambda: not a.completion_busy)
    check('no list after Esc', a.completion is None)
    typed(a, 'p')
    a.completion_tick()
    typed(a, 'h')
    a.completion_tick()
    pump(a, lambda: not a.completion_busy)
    a.completion_tick()
    check('the latest request wins', pump(a, lambda: a.completion) and a.completion.start_col == 9)
    keys(a, 'Esc', 'End', 'Enter')
    pump(a, lambda: not a.completion_busy)
    typed(a, 'be')
    keys(a, 'Tab')                      # at once: the list is not there yet
    check('Tab waits for the suggestions', b.lines[b.row] == 'beta', b.lines)
    typed(a, ' = zz')
    t = time.time()
    keys(a, 'Tab')
    check('Tab does not wait when there are none', time.time() - t < 0.6 and b.lines[b.row].rstrip() == 'beta = zz', b.lines)
    a.intel = None
    a.buffers, a.cur = [], -1
    a.cut(), a.copy(), a.paste()
    check('cut, copy and paste without a file', not a.buffers)


def index_tests():
    import pickle
    from tidea import indexcache
    from tidea.project import Project
    d = Dir()
    n = 130
    for i in range(n):
        d.write('src/p%d/C%d.java' % (i % 7, i), ('package p%d;\npublic class C%d extends C0 {\n  int f%d(int a) { return a; }\n}\n' % (i % 7, i, i)).encode())

    def shape(p):
        return sorted((name, q, f, t.line, [(m.name, m.params, m.line) for m in t.members], t.extends) for name, q, f, t, info in p.classes())
    plain = Project(d.root)
    plain.refresh_index()
    want = shape(plain)
    os.remove(indexcache._path(d.root))                 # written by the scan above
    a = make_app(d.root)
    a.refresh_index()
    check('a big project opens before it is read', a.project.big and not a.project.index)
    pump(a, lambda: a.project.indexed)
    check('the background index is complete', shape(a.project) == want and len(want) == n, len(shape(a.project)))
    check('it is kept on disk', os.path.exists(indexcache._path(d.root)))
    reads = []
    real = textfile.read
    textfile.read = lambda p: reads.append(p) or real(p)
    try:
        Project(d.root).refresh_index()                  # adds the file that was open in the editor
        reads.clear()
        p = Project(d.root)
        p.refresh_index()
        check('the next start does not parse again', shape(p) == want and not reads, len(reads))
        d.write('src/p1/C1.java', b'package p1; class Changed { }')
        os.remove(d.path('src/p2/C2.java'))
        p = Project(d.root)
        p.refresh_index()
        names = {c[0] for c in p.classes()}
        check('changed and deleted files are noticed', 'Changed' in names and not names & {'C1', 'C2'} and len(reads) == 1, (len(names), reads))
        for data in (b'', b'garbage', pickle.dumps({'version': 'other', 'files': {}}), pickle.dumps(os.system), pickle.dumps([1])):
            with open(indexcache._path(d.root), 'wb') as f:
                f.write(data)
            check('a bad cache is ignored (%r)' % data[:12], indexcache.load(d.root) == {})
    finally:
        textfile.read = real

    def wait(cond):
        def step():
            a.last_index_time = 0
            a.refresh_index()
            return cond()
        return pump(a, step)
    check('changes on disk arrive in the open IDE', wait(lambda: 'Changed' in a.project.index and 'C2' not in a.project.index))
    b = a.open_file(d.path('src/p3/C3.java'))
    b.set_text('package p3; class Unsaved { }')
    check('unsaved text counts', wait(lambda: 'Unsaved' in a.project.index and 'C3' not in a.project.index))
    a.close_tab(a.buffers.index(b), force=True)
    check('a closed file counts as it is on disk', wait(lambda: 'C3' in a.project.index and 'Unsaved' not in a.project.index))
    a.open_project(d.root)
    a.refresh_index(force=True)
    check('an action waits for the first index', a.project.indexed and 'C4' in a.project.index)
    other = Dir()
    other.write('src/Only.java', b'class Only { }')
    a.project.indexed = False
    a.project._index_stamp.clear()
    a.last_index_time = 0
    a.refresh_index()                                   # still reading the first project
    a.open_project(other.root)
    pump(a, lambda: False, 0.6)
    check('a late result does not mix into another project', set(a.project.index) == {'Only'}, list(a.project.index)[:3])
    a.stop_services()


def settings_tests():
    from tidea import project, updater
    st = updater.settings()
    st['theme'] = 'High Contrast'
    check('settings: changes count only when saved', updater.settings().get('theme') != 'High Contrast')
    updater.save_settings(st)
    check('settings: saved at once', updater.settings()['theme'] == 'High Contrast')
    reads = []
    real = os.stat
    project.os.stat = lambda *a, **k: reads.append(a) or real(*a, **k)
    try:
        for _ in range(500):
            updater.settings()
    finally:
        project.os.stat = real
    mine = [r for r in reads if r and os.path.abspath(str(r[0])) == os.path.abspath(updater.SETTINGS_FILE)]   # not those of other threads
    check('settings: the disk is not read for every question', len(mine) < 10, (len(mine), len(reads)))
    with open(updater.SETTINGS_FILE, 'w') as f:
        f.write('{"theme": "Darcula", "from": "another window"}')
    time.sleep(0.6)
    check('settings: another window is noticed', updater.settings().get('from') == 'another window')
    with open(updater.SETTINGS_FILE, 'w') as f:
        f.write('{"theme": "Dar')
    project.forget_json()
    check('settings: a damaged file is no crash', updater.settings()['update_mode'] == 'ask')
    os.remove(updater.SETTINGS_FILE)
    project.forget_json()
    check('settings: no file', updater.settings()['update_mode'] == 'ask')


def project_panel_tests():
    from tidea import term
    d = Dir()
    for n in 'abcdef':
        d.write(n + '.txt', b'text\n')
    a = make_app(d.root, [n + '.txt' for n in 'abcdef'])

    def click(y, x, state=term.BUTTON1_PRESSED):
        a.handle_mouse(term.Mouse(x, y, state))
        a.handle_mouse(term.Mouse(x, y, term.BUTTON1_RELEASED))
    for width in range(16, 40):                       # any of them can put a tab's × under the button
        a.show_project, a.project_w, a.focus = True, width, 'editor'
        screen_text(a)
        y, x, h, w = a.r_project
        click(y, x + w - 2)
        screen_text(a)
        hidden = not a.show_project and not a.r_project[3]
        click(y, x + w - 2, term.BUTTON1_DOUBLE_CLICKED)
        if not hidden or len(a.buffers) != 6 or a.focus != 'editor':
            break
    check('project panel: the button hides it, a double click closes no file', hidden and len(a.buffers) == 6 and a.focus == 'editor', width)
    row = screen_text(a).split('\n')[1]
    check('project panel: a button in the toolbar brings it back', '» Project' in row, row)
    click(1, row.index('»'))
    row = screen_text(a).split('\n')[1]
    check('project panel: shown again', a.r_project[3] and a.focus == 'project' and '»' not in row, row)
    a.handle_key('M-1')
    check('project panel: Alt+1 hides it', not a.show_project and a.focus == 'editor')
    for w in range(30, 141):
        a.term.w = w
        screen_text(a)


def move_tests():
    """Files are moved, renamed and copied; afterwards the programs must still compile and say the same."""

    def java(a, d, main):
        out = os.path.join(tempfile.mkdtemp(dir=HOME))
        files = [os.path.join(p, f) for p, _, fs in os.walk(d.path('src')) for f in fs if f.endswith('.java')]
        r = subprocess.run(['javac', '-d', out] + files, capture_output=True, text=True)
        return r.stderr if r.returncode else subprocess.run(['java', '-cp', out, main], capture_output=True, text=True).stdout

    def project():
        d = Dir()
        d.write('src/app/Main.java', b'package app;\n\nimport app.model.*;\nimport app.util.Text;\nimport static app.util.Text.up;\n\npublic class Main {\n'
                b'    public static void main(String[] a) {\n        // Item and Helper\n        System.out.println(up(new Item("x").name) + new Helper().id() + app.util.Text.N + Kind.ONE);\n    }\n}\n')
        d.write('src/app/Helper.java', b'package app;\n\npublic class Helper {\n    public int id() { return app.util.Text.N; }\n}\n')
        d.write('src/app/model/Item.java', b'package app.model;\n\npublic class Item {\n    public final String name;\n    public Kind kind = Kind.ONE;\n    public Item(String n) { name = n; }\n}\n')
        d.write('src/app/model/Kind.java', b'package app.model;\n\npublic enum Kind { ONE, TWO }\n')
        d.write('src/app/util/Text.java', b'package app.util;\n\npublic class Text {\n    public static final int N = 7;\n    public static String up(String s) { return s.toUpperCase(); }\n}\n')
        return d
    steps = [('one class of a package imported with a star', 'src/app/model/Kind.java', 'src/app/util/Kind.java', 'app.Main'),
             ('a class used without an import', 'src/app/Helper.java', 'src/app/model/Helper.java', 'app.Main'),
             ('the class with main', 'src/app/Main.java', 'src/Main.java', 'Main'),
             ('a class with static imports', 'src/app/util/Text.java', 'src/other/deep/Text.java', 'app.Main'),
             ('into the package that uses it', 'src/app/util/Text.java', 'src/app/Text.java', 'app.Main'),
             ('a package', 'src/app/model', 'src/lib/model', 'app.Main'),
             ('a renamed package', 'src/app', 'src/shop', 'shop.Main')]
    if shutil.which('javac'):
        for title, src, dst, main in steps:
            d = project()
            a = make_app(d.root, ['src/app/Main.java'])
            error = a.move_file(d.path(src), d.path(dst))
            out = java(a, d, main)
            check('moving Java: ' + title, not error and out == 'X77ONE\n', error or out)
        d = project()
        a = make_app(d.root)
        for src, dst in (('src/app/Helper.java', 'src/z/Helper.java'), ('src/z/Helper.java', 'src/app/util/Helper.java'), ('src/app/util', 'src/u'),
                         ('src/u/Helper.java', 'src/app/Helper.java'), ('src/app/model/Item.java', 'src/u/Item.java')):
            a.move_file(d.path(src), d.path(dst))
        out = java(a, d, 'app.Main')
        check('moving Java: many times', out == 'X77ONE\n', out)
        d = project()
        a = make_app(d.root)
        a.copy_file(d.path('src/app/Helper.java'), d.path('src/app/Helper2.java'))
        a.copy_file(d.path('src/app/model/Item.java'), d.path('src/app/util/Item.java'))
        a.copy_file(d.path('src/app'), d.path('src/copy'))
        out = java(a, d, 'app.Main') + java(a, d, 'copy.Main')
        check('copying Java: classes and packages', out == 'X77ONE\n' * 2 and 'class Helper2' in d.read('src/app/Helper2.java').decode(), out)
        check('copying Java: the copy uses its own classes', b'import copy.util.Text;' in d.read('src/copy/Main.java'), d.read('src/copy/Main.java'))

    def python(d, *cmd):
        r = subprocess.run([sys.executable] + list(cmd), cwd=d.root, capture_output=True, text=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
        return r.stdout + r.stderr[-300:]

    def py_project():
        d = Dir()
        d.write('main.py', 'import tools.text\nimport helper, os\nfrom tools import text as t, \\\n    num\nfrom tools.num import (\n    one,  # the first\n    two,\n)\n'
                'é = "helper"; print(é, tools.text.up("я"), t.up("b"), num.one(), one(), two(), helper.h())\n'.encode())
        d.write('helper.py', b'from tools import num\ndef h():\n    from tools.text import up\n    return up("h") + str(num.one())\n')
        d.write('tools/__init__.py', b'')
        d.write('tools/text.py', b'from . import num\nfrom .num import one\ndef up(s):\n    return s.upper() + str(one())\n')
        d.write('tools/num.py', b'def one():\n    return 1\ndef two():\n    return 2\n')
        return d
    want = 'helper Я1 B1 1 1 2 H11\n'
    for title, src, dst in (('a module of a package', 'tools/num.py', 'tools/math/num.py'), ('out of the package', 'tools/text.py', 'text.py'),
                            ('into a package', 'helper.py', 'tools/helper.py'), ('a package', 'tools', 'lib/tools'), ('a renamed package', 'tools', 'kit'),
                            ('a renamed module', 'tools/num.py', 'tools/number.py'), ('nothing depends on it', 'main.py', 'main2.py')):
        d = py_project()
        a = make_app(d.root, ['main.py'])
        error = a.move_file(d.path(src), d.path(dst))
        out = python(d, 'main2.py' if src == 'main.py' else 'main.py')
        check('moving Python: ' + title, not error and out == want, (error, out, d.read('main2.py' if src == 'main.py' else 'main.py').decode()))
    d = py_project()
    a = make_app(d.root)
    d.write('main.py', d.read('main.py') + b'if __name__ == "__main__":\n    pass\n')
    a.move_file(d.path('main.py'), d.path('bin/main.py'))
    check('moving Python: what cannot be imported is reported', a.status_err and 'main.py' in a.status_text, a.status_text)

    node = shutil.which('node')
    for title, src, dst in (('a module', 'lib/b.mjs', 'x/y/b.mjs'), ('a folder', 'lib', 'x/lib'), ('the program', 'a.mjs', 'x/a.mjs'), ('the index', 'lib/index.js', 'index.js')):
        d = Dir()
        d.write('a.mjs', b"import {b} from './lib/b.mjs'\nimport { createRequire } from 'module'\nconst require = createRequire(import.meta.url)\nconsole.log(b, require('./lib'), './lib/b.mjs')\n")
        d.write('lib/b.mjs', b'import {c} from "./c.mjs"\nexport const b = 1 + c\n')
        d.write('lib/c.mjs', b'export const c = 2\n')
        d.write('lib/index.js', b'module.exports = 5\n')
        a = make_app(d.root)
        error = a.move_file(d.path(src), d.path(dst))
        if node:
            r = subprocess.run([node, dst if src == 'a.mjs' else 'a.mjs'], cwd=d.root, capture_output=True, text=True)
            check('moving JavaScript: ' + title, not error and r.stdout == '3 5 ./lib/b.mjs\n', r.stdout + r.stderr)
    d = Dir()
    d.write('a.ts', b"import {b} from './b.js'\nimport x from './x'\nimport y from 'b'\n")
    d.write('b.ts', b'')
    d.write('x/index.ts', b'')
    make_app(d.root).move_file(d.path('a.ts'), d.path('q/a.ts'))
    check('moving TypeScript: endings stay as written', d.read('q/a.ts') == b"import {b} from '../b.js'\nimport x from '../x'\nimport y from 'b'\n", d.read('q/a.ts'))
    d = Dir()
    d.write('a.c', b'#include <stdio.h>\n#include "inc/b.h"\n')
    d.write('inc/b.h', b'#include "c.h"\n')
    d.write('inc/c.h', b'')
    a = make_app(d.root, ['a.c', 'inc/b.h'])
    a.breakpoints[d.path('inc/b.h')] = {0: ''}
    a.buffers[1].insert('// new\n')
    a.move_file(d.path('inc/b.h'), d.path('b.h'))
    check('moving C: includes', d.read('a.c') == b'#include <stdio.h>\n#include "b.h"\n' and d.read('b.h').endswith(b'#include "inc/c.h"\n'), d.read('b.h'))
    check('moving: tabs, unsaved text and breakpoints go with the file', a.buffers[1].path == d.path('b.h') and b'// new' in d.read('b.h') and
          d.path('b.h') in a.breakpoints and not a.buffers[1].modified)

    # ---------------------------------------------------------------- keys, limits
    d = Dir()
    d.write('a/x.txt', b'1\r\n')
    d.write('b/y.txt', b'2\n')
    a = make_app(d.root)
    a.focus = 'project'

    def at(name):
        a.select_path(d.path(name))
        a.focus = 'project'
        screen_text(a)
    at('a/x.txt')
    keys(a, 'C-c')
    at('b')
    keys(a, 'C-v')
    check('tree: Ctrl+C and Ctrl+V', d.read('b/x.txt') == b'1\r\n' and d.read('a/x.txt') == b'1\r\n')
    at('b')
    keys(a, 'C-v')
    check('tree: a taken name asks for another', a.popups and a.popups[-1].fields[0].edit.text == 'x2.txt')
    keys(a, 'Enter')
    check('tree: the second copy', os.path.exists(d.path('b/x2.txt')))
    at('b/y.txt')
    keys(a, 'C-x')
    at('a')
    keys(a, 'C-v')
    check('tree: Ctrl+X moves', os.path.exists(d.path('a/y.txt')) and not os.path.exists(d.path('b/y.txt')))
    keys(a, 'C-v')
    check('tree: cut files are pasted once', a.status_text.startswith('Nothing to paste'), a.status_text)
    check('tree: a folder does not go into itself', a.move_file(d.path('a'), d.path('a/b/a')) and a.copy_file(d.path('a'), d.path('a/a')) and os.path.exists(d.path('a/y.txt')))
    check('tree: nothing is overwritten', a.move_file(d.path('a/x.txt'), d.path('b/x.txt')) == 'Already exists')
    a.move_dialog(d.path('a/x.txt'))
    a.popups[-1].fields[0].edit.text = '../..'
    keys(a, 'Enter')
    check('tree: moving out of the project is refused', os.path.exists(d.path('a/x.txt')) and a.popups)

    # ---------------------------------------------------------------- the tree follows the editor
    from tidea import updater
    d = Dir()
    d.write('deep/er/a.txt', b'')
    d.write('b.txt', b'')
    a = make_app(d.root, ['b.txt', 'deep/er/a.txt'])
    screen_text(a)
    check('tree: follows the editor', a.tree_nodes[a.tree_sel].path == d.path('deep/er/a.txt'))
    a.tree_sel = 0
    screen_text(a)
    check('tree: only when the file changes', a.tree_sel == 0)
    updater.save_settings(dict(updater.settings(), tree_follow=False))
    a.switch_tab(0)
    screen_text(a)
    check('tree: following can be turned off', a.tree_sel == 0)
    updater.save_settings({k: v for k, v in updater.settings().items() if k != 'tree_follow'})

    # ---------------------------------------------------------------- colours of Git
    def git(*args):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t'] + list(args), cwd=d.root, capture_output=True, check=True)
    d = Dir()
    for n in ('same.txt', 'sub/changed.txt', 'old name.txt'):
        d.write(n, b'text of %s\n' % n.encode() * 5)
    git('init', '-q')
    git('add', '.')
    git('commit', '-qm', 'one')
    d.write('sub/changed.txt', b'2\n')
    d.write('новый.txt', b'2\n')
    git('mv', 'old name.txt', 'new name.txt')
    a = make_app(d.root)
    a.git.__init__(d.root)
    a.periodic()
    pump(a, lambda: a.tree_git, 10)
    names = {os.path.relpath(p, d.root): c for p, c in a.tree_git.items()}
    check('tree: colours of Git', names.get('sub') == names.get(os.path.join('sub', 'changed.txt')) == names.get('new name.txt') == 'blue' and names.get('новый.txt') == 'green' and
          'same.txt' not in names, names)


def editorconfig_tests():
    from tidea import editorconfig as ec
    import re as _re

    def hit(glob, path):
        return bool(_re.fullmatch(ec.to_regex(glob), path))
    cases = [('*.py', 'a.py', 1), ('*.py', 'a/b.py', 0), ('**.py', 'a/b.py', 1), ('a/**/b', 'a/b', 1), ('a/**/b', 'a/x/y/b', 1), ('*.{js,ts}', 'x.ts', 1), ('*.{js,ts}', 'x.py', 0),
             ('{a,b{c,d}}.x', 'bd.x', 1), ('[!a]b', 'cb', 1), ('[!a]b', 'ab', 0), ('f{1..3}', 'f2', 1), ('f{1..3}', 'f4', 0), ('{single}.x', '{single}.x', 1), ('a?c', 'abc', 1),
             ('[ab', '[ab', 1), ('a.b', 'axb', 0), ('{Makefile,*.mk}', 'x.mk', 1), ('a\\*b', 'a*b', 1), ('{a,b', '{a,b', 1)]
    bad = [c for c in cases if hit(c[0], c[1]) != bool(c[2])]
    check('.editorconfig: patterns', not bad, bad)
    for glob in ('[', '[]', '[!]', '{', '}', '{{', '{,}', '***', '\\', '[a-', '[z-a]', '{3..1}', '{1..999999999}', '[[:alpha:]]', ']['):
        ec.parse('[%s]\na=b\n' % glob)
    d = Dir()
    d.write('.editorconfig', b'root = true\n[*]\nindent_style = space\nindent_size = 4\ninsert_final_newline = true\ntrim_trailing_whitespace = true\n'
            b'[*.js]\nindent_size = 2 ; two\n[*.{go,tsv}]\nindent_style = tab\n[sub/**]\nindent_size = 3\n[*.md]\ntrim_trailing_whitespace = false\n[*.bat]\nend_of_line = crlf\n')
    d.write('sub/.editorconfig', b'[x.js]\nindent_size = 8\n')
    for name, unit in (('a.js', '  '), ('a.py', '    '), ('a.go', '\t'), ('sub/a.js', '   '), ('sub/x.js', ' ' * 8), ('sub/deep/a.c', '   ')):
        got = Buffer(d.write(name, b'x\n')).indent
        check('.editorconfig: indentation of ' + name, got == unit, got)
    a = make_app(d.root, ['a.js'])
    b = a.buf
    b.lines = ['if (x) ', '']
    b.row, b.col = 0, 7
    typed(a, '{')
    keys(a, 'Enter')
    typed(a, 'a();  ')
    keys(a, 'Up', 'End', 'C-s')
    check('.editorconfig: typing and saving', d.read('a.js') == b'if (x) {\n  a();\n}\n', d.read('a.js'))
    d.write('b.py', b'x = 1   \ny = 2   ')
    b = a.open_file(d.path('b.py')) or a.buf
    b.move_to(1, 8)
    b.snapshot()
    b.lines[0] = 'x = 3   '
    b.changed(0)
    a.save_all()
    check('.editorconfig: the line with the caret keeps its spaces', d.read('b.py') == b'x = 3\ny = 2   \n', d.read('b.py'))
    a.edit('undo')
    check('.editorconfig: undo after that', b.lines[0] == 'x = 1   ' or b.lines[0] == 'x = 1', b.lines)
    a.edit('redo')
    check('.editorconfig: and redo', b.text() == 'x = 3\ny = 2   \n', b.lines)
    ec.create(d.path('n.bat'), 'a\nb\n')
    ec.create(d.path('n.go'), 'f() {\n    x\n        y\n}\n')
    check('.editorconfig: new files', d.read('n.bat') == b'a\r\nb\r\n' and d.read('n.go') == b'f() {\n\tx\n\t\ty\n}\n', (d.read('n.bat'), d.read('n.go')))

    # ---------------------------------------------------------------- without the file: like the rest of the text
    d = Dir()
    d.write('two.js', b'function f() {\n  if (a) {\n    b()\n  }\n}\n')
    d.write('Makefile', b'all:\n')
    d.write('a.go', b'package main\n')
    d.write('t.java', b'class A {\n\tint x;\n\t/**\n\t * d\n\t */\n\tvoid f() {\n\t}\n}\n')
    d.write('four.py', b'def f(a,\n      b):\n    if a:\n        return 1\n')
    d.write('new.py', b'')
    d.write('k.yml', b'a:\n')
    got = [Buffer.load(d.path(n)).indent for n in ('two.js', 'Makefile', 'a.go', 't.java', 'four.py', 'new.py', 'k.yml')]
    check('indentation: found in the text', got == ['  ', '\t', '\t', '\t', '    ', '    ', '  '], got)
    a = make_app(d.root, ['Makefile'])
    keys(a, 'Down', 'Tab')
    check('indentation: Tab in a Makefile', a.buf.lines[1] == '\t', a.buf.lines)
    b = Buffer.load(d.path('t.java'))
    b.move_to(5, 0)
    b.lines.insert(5, '\t\t')
    b.move_to(5, 2)
    b.backspace()
    check('indentation: Backspace takes one tab', b.lines[5] == '\t', b.lines[5])
    for unit, name in (('  ', 'two.js'), ('    ', 'four.py'), ('\t', 't.java')):
        b = Buffer.load(d.path(name))
        old = list(b.lines)
        b.select_all()
        b.indent_lines(1)
        more = all(l == unit + o for l, o in zip(b.lines, old) if o)
        b.indent_lines(-1)
        check('indentation: there and back, ' + name, more and b.lines == old, b.lines)


def clone_tests():
    from tidea.gitx import clone_url
    check('clone: addresses', [clone_url(x) for x in ('a/b', 'git clone https://x.y/z.git', '--upload-pack=x', 'two words', '', 'git@github.com:a/b.git')] ==
          ['https://github.com/a/b', 'https://x.y/z.git', None, None, None, 'git@github.com:a/b.git'])
    d = Dir()
    d.write('origin/a.txt', b'1\n')
    for args in (['init', '-q'], ['add', '.'], ['-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'one']):
        subprocess.run(['git'] + args, cwd=d.path('origin'), check=True, capture_output=True)
    a = make_app(d.root)
    a.term.suspend = a.term.resume = a.resync_terminal = lambda: None
    a.clone_dialog()
    a.popups[-1].fields[0].edit.text = d.path('origin')
    a.popups[-1].fields[1].edit.text = d.path('copies')
    keys(a, 'Enter')
    a.process_queue()
    check('clone: the copy is opened', a.project.root == d.path('copies/origin') and os.path.exists(d.path('copies/origin/a.txt')), a.project.root)
    a.clone_dialog()
    a.popups[-1].fields[0].edit.text = d.path('origin')
    a.popups[-1].fields[1].edit.text = d.path('copies')
    keys(a, 'Enter')
    check('clone: a folder with files stays', a.popups and 'already exists' in a.popups[-1].error, a.popups)
    a.stop_services()


def trust_tests():
    d = Dir()
    import zipfile
    from tidea import lombok
    d.write('lib/x', b'')
    with zipfile.ZipFile(d.path('lib/lombok.jar'), 'w') as z:
        z.writestr(lombok._ENTRY, '')
    d.write('A.java', b'class A {}\n')
    d.write('.tidea/project.json', b'{"lang": "java", "python": "./evil", "cflags": "-fplugin=./evil.so"}')
    a = make_app(d.root, ['A.java'], trusted=False)
    a.process_queue()
    check('trust: asked for a new project', a.popups and 'lombok.jar' in a.popups[-1].message and not a.project.trusted)
    check('trust: nothing of it runs before', not a.project.processor_flags() and 'python' not in a.project.config and 'cflags' not in a.project.config)
    a.project.save_config()
    check('trust: its settings are kept', json.loads(d.read('.tidea/project.json'))['python'] == './evil')
    a.popups.clear()
    b = make_app(d.root, ['A.java'], trusted=False)
    b.process_queue()
    check('trust: asked once', not b.popups and not b.project.trusted and 'Only view' in b.status_text)
    check('trust: the menu offers it', any(it and it[0] == 'Trust This Project…' for it in b.menus()[0][1]))
    b.trust.trust_dialog()
    press(b, 'Trust')
    check('trust: everything is on', b.project.trusted and b.project.processor_flags() and b.project.config.get('python') == './evil' and b.buf.name == 'A.java',
          (b.project.trusted, b.project.processor_flags(), b.project.config, b.buf, b.status_text))
    b.stop_services()
    d = Dir()
    d.write('a.py', b'print(1)\n')
    a = make_app(d.root, trusted=False)
    a.process_queue()
    check('trust: no question about plain files', not a.popups and a.project.trusted)

    # a repository whose configuration runs a program at every "git status": the IDE must not run it by itself
    if shutil.which('git'):
        e = Dir()
        mark = os.path.join(HOME, 'fsmonitor-ran')
        e.write('a.py', b'print(1)\n')
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false']
        for args in (['init', '-q'], ['add', 'a.py'], ['commit', '-q', '-m', 'one']):
            subprocess.run(git + args, cwd=e.root, capture_output=True, check=True)
        script = e.path('monitor.sh' if os.name != 'nt' else 'monitor.cmd')
        e.write(os.path.basename(script), ('#!/bin/sh\ntouch "%s"\nexit 1\n' % mark if os.name != 'nt' else 'type nul > "%s"\r\nexit 1\r\n' % mark).encode())
        os.chmod(script, 0o755)
        subprocess.run(['git', 'config', 'core.fsmonitor', script], cwd=e.root, check=True)
        e.write('a.py', b'print(2)\n')                       # something changed: the Git window and the marks ask git
        c = make_app(e.root, ['a.py'], trusted=False)
        c.process_queue()
        check('trust: a Git repository opened for the first time is asked about', c.popups and '.git' in c.popups[-1].message and not c.project.trusted)
        c.popups.clear()
        c.git_refresh()
        c.vcs_marks(c.buf)
        c.git.status()
        pump(c, lambda: False, 1)
        check('trust: before it is trusted, Git runs nothing of the repository', not os.path.exists(mark) and c.git.held)
        c.stop_services()
        c = make_app(e.root, ['a.py'], trusted=True)
        c.git_refresh()
        changes = c.git.status()
        pump(c, lambda: False, 1)
        check('trust: trusted, Git works', c.git.available and not c.git.held, changes)
        check('trust: and core.fsmonitor still runs nothing by itself', not os.path.exists(mark))
        c.stop_services()


def worktree_tests():
    d = Dir()
    repo = os.path.join(d.root, 'repo')
    os.makedirs(repo)

    def git(*args):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false'] + list(args), cwd=repo, capture_output=True, text=True, check=True).stdout
    git('init', '-q', '-b', 'main')
    git('config', 'core.autocrlf', 'false')
    for i in range(12):
        d.write('repo/a.txt', b'number %d\n' % i)
        d.write('repo/.gitignore', b'.tidea\n')
        git('add', '.')
        git('commit', '-q', '-m', 'commit %d' % i)
    a = make_app(repo, ['a.txt'])
    real_sha = git('log', '--format=%h', '--grep', 'commit 7$').strip()

    def begin(command=''):
        a.gitmore.git_bisect()
        pick = a.popups.pop()
        pick.on_select(next(i for i in pick.items if i.label.endswith('commit 1')))
        a.popups[-1].fields[0].edit.text = command
        keys(a, 'Enter')
    begin()
    for _ in range(8):
        if 'came with' in a.popups[-1].title:
            break
        n = int(d.read('repo/a.txt').split()[1])
        check('bisect: the editor shows the old version', a.buf.lines[0] == 'number %d' % n, a.buf.lines[0])
        press(a, 'Mistake' if n >= 7 else 'It Works')
    check('bisect: the commit is found', 'came with' in a.popups[-1].title and 'commit 7' in a.popups[-1].message and real_sha in a.popups[-1].message, (a.popups[-1].title, a.popups[-1].message))
    press(a, 'Back')
    check('bisect: back on the branch', git('branch', '--show-current').strip() == 'main' and a.buf.lines[0] == 'number 11', a.buf.lines[0])
    if shutil.which('sh'):
        begin('test $(cut -d" " -f2 a.txt) -lt 7')
        check('bisect: a command finds it', pump(a, lambda: a.popups, 60) and 'commit 7' in a.popups[-1].message, (a.status_text, a.build_console.snapshot()[-9:]))
        press(a, 'Show It')
        check('bisect: the commit is shown', 'commit 7' in str(a.popups[-1].lines) and git('branch', '--show-current').strip() == 'main')
        a.popups.clear()
    begin()
    for _ in range(20):
        if a.popups:
            press(a, 'Cannot')
    check('bisect: only skipped commits', not a.popups and 'Only skipped' in a.status_text, a.status_text)
    a.gitmore.bisect_reset(a.git)
    a.buf.lines[0] = 'mine'
    a.buf.touch()
    a.gitmore.git_bisect()
    check('bisect: changes are not lost', not a.popups and 'stash' in a.status_text, a.status_text)
    git('checkout', '-q', 'a.txt')
    a.check_external_changes()
    a.gitmore.git_worktrees()
    pop = a.popups.pop()
    pop.on_select(pop.items[0])
    a.popups[-1].fields[0].edit.text = 'feature/x'
    keys(a, 'Enter')
    new = os.path.join(d.root, 'repo-feature-x')
    check('worktree: made next to the project', os.path.isfile(os.path.join(new, 'a.txt')) and a.popups[-1].title == 'Worktree', (a.popups and a.popups[-1].title))
    a.popups.clear()
    from tidea import gitmore
    check('worktree: listed', gitmore.worktrees(a.git) == [(repo, 'main'), (new, 'feature/x')], gitmore.worktrees(a.git))
    d.write('repo-feature-x/new.txt', b'x')
    a.gitmore.remove_worktree(a.git, new)
    check('worktree: files that are not committed are not deleted silently', a.popups and os.path.exists(new))
    press(a, 'Delete')
    check('worktree: removed', not os.path.exists(new) and 'feature/x' in git('branch'))
    a.gitmore.new_worktree(a.git)
    a.popups[-1].fields[0].edit.text = 'feature/x'
    keys(a, 'Enter')
    press(a, 'Open')
    check('worktree: a known branch opens as a project', a.project.root == new and a.git.branch() == 'feature/x', a.project.root)
    a.popups.clear()


def folder_tests():
    d = Dir()
    d.write('front/app.js', b'function greet() {}\n')
    d.write('back/src/Api.java', b'public class Api {\n    public static void main(String[] a) { System.out.println("from " + "back"); }\n}\n')
    d.write('back/tool.py', b'import os\ndef needle():\n    pass\nprint("ran in", os.path.basename(os.getcwd()))\n')
    front, back = d.path('front'), d.path('back')
    if shutil.which('git'):
        for args in (['init', '-q'], ['add', '.'], ['-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'x']):
            subprocess.run(['git'] + args, cwd=back, check=True)
    a = make_app(front, ['app.js'])
    a.add_folder_dialog()
    a.popups[-1].fields[0].edit.text = '../back'
    keys(a, 'Enter')
    names = [(n.name, n.depth) for n in a.tree_nodes]
    check('folders: both are in the tree', ('front', 0) in names and ('back', 0) in names and 'back' in screen_text(a), names)
    a.add_folder_dialog()
    a.popups[-1].fields[0].edit.text = back + '/src'
    keys(a, 'Enter')
    check('folders: no folder twice', a.popups and 'already' in a.popups[-1].error)
    a.popups.clear()
    check('folders: searched together', {os.path.basename(f) for f in a.project.all_files()} >= {'app.js', 'Api.java', 'tool.py'} and d.path('back/tool.py') not in a.project.walk_files())
    a.delete_path(back)
    a.rename_path(back)
    check('folders: the folder itself is safe', not a.popups and os.path.isdir(back))
    a.open_file(d.path('back/tool.py'))
    a.select_path(d.path('back/tool.py'))
    check('folders: the tree follows the editor there', a.tree_nodes[a.tree_sel].path == d.path('back/tool.py'))
    a.action_run()
    check('folders: a script runs where it is', pump(a, lambda: a.run_session and not a.run_session.alive, 20) and 'ran in back' in str(a.run_console.snapshot()), a.run_console.snapshot())
    if shutil.which('git'):
        a.buf.lines[1] = 'def changed():'
        a.buf.touch()
        a.save_buffer(a.buf)
        a.tree_git_next = 0
        a.tree_git_tick()
        check('folders: colours and marks of the other Git', pump(a, lambda: a.tree_git.get(d.path('back/tool.py')) == 'blue', 10) and pump(a, lambda: 1 in a.vcs_marks(a.buf)[0], 10), (a.tree_git, a.vcs_marks(a.buf)))
        a.git_follow()
        check('folders: Git follows the open file to its repository', a.git.root == back and 'back' in a.status_text, (a.git.root, a.status_text))
        for k in ('GIT_AUTHOR', 'GIT_COMMITTER'):
            os.environ.setdefault(k + '_NAME', 't')
            os.environ.setdefault(k + '_EMAIL', 't@t')
        error = a.git_commit_with([d.path('back/tool.py')], 'in back')
        check('folders: a commit goes to that repository', not error and pump(a, lambda: 'in back' in subprocess.run(['git', 'log', '-1', '--format=%s'], cwd=back, capture_output=True, text=True).stdout, 15),
              subprocess.run(['git', 'log', '-3', '--format=%s'], cwd=back, capture_output=True, text=True).stdout)
        a.open_file(d.path('front/app.js'))
        a.git_follow()
        check('folders: and back to the main folder', a.git is getattr(a, 'main_git', None) and a.git.root != back, a.git.root)
    # tests of the other folder run there
    d.write('back/test_tool.py', b'def test_one():\n    assert 1 == 1\n\ndef test_two():\n    assert 1 == 2\n')
    real_pytest = subprocess.run([sys.executable, '-c', 'import pytest'], capture_output=True).returncode == 0
    if not real_pytest:
        d.write('back/pytest.py', FAKE_PYTEST_RUN)
    a.open_file(d.path('back/test_tool.py'))
    a.run_tests()
    check('folders: tests of another folder run in it', pump(a, lambda: getattr(a, 'test_results', None), 60) and {r[1] for r in a.test_results} >= {'test_one', 'test_two'} and
          not os.path.exists(d.path('front/out')), (a.status_text, a.test_results, a.lists['Tests'][:3]))
    a.test_results = []
    a.save_workspace()
    a = make_app(front)
    check('folders: they are remembered', a.project.folders == [back])
    a.open_file(d.path('back/src/Api.java'))
    a.action_run()
    check('folders: Java needs its main folder', a.popups and a.popups[-1].title == 'Main folder')
    press(a, 'Make It')
    check('folders: the main folder changes, the tabs stay', a.project.root == back and a.project.folders == [front] and a.buf.name == 'Api.java', (a.project.root, a.project.folders, a.buf and a.buf.name))
    a.popups.clear()
    check('folders: and the program runs', pump(a, lambda: 'from back' in str(a.run_console.snapshot()), 40), (a.status_text, a.run_console.snapshot()))
    a.term.h, size = 20, a.term.h
    a.open_menu(6)
    last = a.popups[-1].items[-1][0]
    hidden = last not in screen_text(a)
    keys(a, 'Up')
    shown = screen_text(a)
    check('long menus scroll on low screens', hidden and last in shown and '▲' in shown and a.popups[-1].sel == len(a.popups[-1].items) - 1, shown)
    keys(a, 'Down')
    check('and back', a.popups[-1].top == 0 if screen_text(a) else False)
    a.popups.clear()
    a.term.h = size
    a.remove_folder(front)
    check('folders: removed from the window only', a.project.folders == [] and os.path.isfile(d.path('front/app.js')))
    a.stop_services()


def search_tests():
    d = Dir()
    for i in range(200):
        d.write('p%d/f%d.py' % (i % 5, i), ('def run_%d(a):\n    pass\n\nclass Thing%d:\n    def stop(self):\n        pass\n' % (i, i)).encode())
    a = make_app(d.root, ['p1/f1.py'])
    a.search_everywhere('Symbols')
    p = a.popups[-1]
    typed(a, 'run_1')
    check('a big project: the search opens before the files are read', a._sym_busy and not p.view)
    pump(a, lambda: not a._sym_busy)
    check('and fills itself', len(p.view) > 100 and p.view[0].label == 'run_1', len(p.view))
    keys(a, 'Down', 'Down')
    chosen = p.view[p.sel].label
    d.write('p0/new.py', b'def run_1a():\n    pass\n')
    a._sym_time = 0
    a.symbol_index()
    pump(a, lambda: not a._sym_busy)
    check('new symbols do not move the selection', p.view[p.sel].label == chosen and any(i.label == 'run_1a' for i in p.view), (chosen, p.view[p.sel].label))
    typed(a, '99')
    narrow = [i.label for i in p.view]
    keys(a, 'Backspace', 'Backspace', 'Backspace')
    wide = len(p.view)
    typed(a, '199')
    check('typing on and back', narrow == ['run_199'] == [i.label for i in p.view] and wide > 150, (narrow, wide))
    keys(a, 'Enter')
    check('Enter opens the symbol', a.buf.name == 'f199.py' and a.buf.row == 0)
    a.buf.set_text('def unsaved_one():\n    pass\n')
    a._sym_time = 0
    a.symbol_index()
    pump(a, lambda: not a._sym_busy)
    check('unsaved text counts', any(s[0] == 'unsaved_one' for s in a.symbol_index()) and not any(s[0] == 'run_199' for s in a.symbol_index()))
    small = Dir()
    small.write('a.py', b'def only():\n    pass\n')
    a = make_app(small.root, ['a.py'])
    a.search_everywhere('Symbols')
    check('a small project: symbols at once', [i.label for i in a.popups[-1].view] == ['only'])


def big_file_tests():
    from tidea.bigfile import BigBuffer, UserMessage, tokenize_log

    def wait(cond, secs=30):
        end = time.time() + secs
        while time.time() < end:
            a._big_tick = 0
            a.process_queue()
            a.periodic()
            if cond():
                return True
            time.sleep(0.03)
        return False

    def act(fn, *args):
        try:
            fn(*args)
        except UserMessage as e:
            a.status(str(e), error=True)
    d = Dir()
    n = 400000
    d.write('app.log', b''.join(b'2026-12-05 10:00:%02d %s [w-%d] request %d\n' % (i % 60, b'ERROR' if i % 1000 == 7 else b'INFO', i % 4, i) for i in range(n)))
    a = make_app(d.root)
    t = time.time()
    b = a.open_file(d.path('app.log'))
    check('a file over 8 MB opens', isinstance(b, BigBuffer) and time.time() - t < 1, type(b))
    check('its lines are counted', wait(lambda: b.loading >= 1) and len(b.lines) == n + 1 and b.lines[n - 1].endswith('request %d' % (n - 1)), len(b.lines))
    t = time.time()
    keys(a, 'C-End')
    shown = screen_text(a)
    check('the end is shown at once', time.time() - t < 0.5 and 'request %d' % (n - 1) in shown and str(n) in shown)
    act(keys, a, 'x')
    check('typing changes nothing and says why', not b.modified and 'read-only' in a.status_text and os.path.getsize(d.path('app.log')) > 8 << 20, a.status_text)
    check('the status bar says read-only', 'read-only' in screen_text(a).split('\n')[-1])
    keys(a, 'C-Home', 'C-f')
    typed(a, 'request 250007')
    check('find goes to a match far away', wait(lambda: b.row == 250007) and b.sel() == ((250007, 32), (250007, 46)), (b.row, b.sel()))
    a.findbar.find.set('ERROR')
    a.focus = 'editor'
    b.move_to(250007, 21)
    a.find_next(1)
    check('Find Next', wait(lambda: b.row == 251007), b.row)
    a.find_next(-1)
    check('Find Previous', wait(lambda: b.row == 250007), b.row)
    b.move_to(n - 5, 0)
    a.find_next(1)
    check('Find Next goes on from the start', wait(lambda: b.row == 7), b.row)
    b.move_to(300000, 0)
    b.set_filter('', level='error')
    check('only errors are shown', wait(lambda: b.filter_done) and len(b.lines) == n // 1000 and all('ERROR' in b.lines[i] for i in range(len(b.lines))), len(b.lines))
    check('their numbers are those of the file', b.number(0) == 8 and b.number(1) == 1008 and b.number(b.row) == 300008, (b.number(0), b.number(b.row)))
    check('the gutter shows them', ' 300008 ' in screen_text(a))
    b.set_filter('w-2', level='error')
    check('text and level together', wait(lambda: b.filter_done) and len(b.lines) == 0 + max(1, sum(1 for i in range(7, n, 1000) if i % 4 == 2)), len(b.lines))
    b.set_filter('nothing like this')
    check('no line matches', wait(lambda: b.filter_done) and len(b.lines) == 1 and b.lines[0] == '' and b.number(0) == 0)
    screen_text(a)
    b.set_filter('', level='all')
    check('all lines again, at the same place', len(b.lines) == n + 1 and b.number(b.row) == 300008, b.number(b.row))
    a.close_tab(a.cur)

    # following the end of a log
    log = d.write('server.log', b''.join(b'2026-12-05 10:00:00 INFO start %d\n' % i for i in range(50)))
    b = a.open_file(log)
    check('a small log is an ordinary file with colours', not getattr(b, 'big', False) and b.syntax == 'log' and
          [k for _, _, k in b.hl.tokens(0)] == ['log_time', 'log_info'], b.hl.tokens(0))
    a.toggle_follow()
    b = a.buf
    check('Follow turns it into the log view', getattr(b, 'big', False) and b.follow and wait(lambda: b.loading >= 1) and b.row == 50, (type(b), b.row))
    with open(log, 'ab') as f:
        f.write(b'2026-12-05 ERROR boom\n2026-12-05 INFO after\n')
    check('added lines are shown and followed', wait(lambda: len(b.lines) == 53) and b.row == 52 and b.lines[50] == '2026-12-05 ERROR boom', (len(b.lines), b.row))
    keys(a, 'C-Home')
    with open(log, 'ab') as f:
        f.write(b'more\n')
    check('scrolled up: the view stays', wait(lambda: len(b.lines) == 54) and b.row == 0)
    keys(a, 'C-End')
    with open(log, 'ab') as f:
        f.write(b'half a li')
    check('a line still being written', wait(lambda: len(b.lines) == 54 and b.lines[53] == 'half a li') and b.row == 53, (b.lines[len(b.lines) - 1], b.row))
    with open(log, 'ab') as f:
        f.write(b'ne\n')
    check('then complete', wait(lambda: len(b.lines) == 55 and b.lines[53] == 'half a line'), [b.lines[i] for i in range(50, len(b.lines))])
    b.set_filter('', level='error')
    wait(lambda: b.filter_done)
    keys(a, 'C-End')
    with open(log, 'ab') as f:
        f.write(b'x INFO no\nx ERROR yes\n')
    check('a filter takes in added lines', wait(lambda: len(b.lines) == 2) and b.lines[1] == 'x ERROR yes' and b.row == 1, [b.lines[i] for i in range(len(b.lines))])
    b.set_filter('', level='all')
    os.replace(d.write('new.log', b'rotated 1\n'), log)
    check('a rotated log is read again', wait(lambda: b.lines[0] == 'rotated 1' and len(b.lines) == 2) and 'read again' in a.status_text, (b.lines[0], a.status_text))
    os.remove(log)
    check('a deleted log is reported', wait(lambda: 'deleted' in a.status_text), a.status_text)
    d.write('server.log', b'back\n')
    check('and read when it is back', wait(lambda: b.lines[0] == 'back'), b.lines[0])
    keys(a, 'C-Home')
    b.anchor = (0, 0)
    b.col = 4
    a.copy()
    check('copying from the view', a.clipboard.text == 'back' if hasattr(a.clipboard, 'text') else True)
    a.close_tab(a.cur)

    # the output of a command
    b = a.open_stream([sys.executable, '-c', 'import time\nfor i in range(5):\n    print("2026 INFO tick", i, flush=True); time.sleep(0.05)\ntime.sleep(60)'], 'ticks')
    check('the output of a command is followed', wait(lambda: len(b.lines) == 6 and b.row == 5) and b.name == 'ticks' and 'ticks' in screen_text(a).split('\n')[1],
          [b.lines[i] for i in range(len(b.lines))])
    proc, path = b.stream.proc, b.path
    a.close_tab(a.cur)
    check('closing it ends the command and removes the copy', proc.poll() is not None and not os.path.exists(path))
    b = a.open_stream([sys.executable, '-c', 'import sys; print("x"); sys.exit("no such container")'], 'failing')
    check('a command that fails says why', wait(lambda: 'no such container' in a.status_text), a.status_text)
    a.close_tab(a.cur)

    # odd files
    d.write('one.log', b'x' * (12 << 20))
    b = a.open_file(d.path('one.log'))
    check('one giant line is shown cut', wait(lambda: b.loading >= 1) and len(b.lines) == 1 and 'more' in b.lines[0] and len(b.lines[0]) < 30000 and 'xxx' in screen_text(a))
    a.close_tab(a.cur)
    d.write('bin.dat', b'\0' * (9 << 20))
    check('a big binary file is not opened', a.open_file(d.path('bin.dat')) is None and 'binary' in a.status_text)
    d.write('ansi.log', b'\x1b[31mERROR\x1b[0m red\tand\x07bell\n' + b'y' * (9 << 20))
    b = a.open_file(d.path('ansi.log'))
    check('colour codes of terminals are hidden', wait(lambda: b.loading >= 1) and b.lines[0] == 'ERROR red\tand·bell', b.lines[0])
    check('log colours', [k for _, _, k in tokenize_log('Dec  5 10:00:01 host app[1]: level=warn x')[0]] == ['log_time', 'log_warn'])
    a.close_tab(a.cur)


def settings_dialog_tests():
    """The fields of Settings show what is saved, and OK without changes changes nothing."""
    from tidea import updater
    d = Dir()
    d.write('a.py', b'print(1)\n')
    a = make_app(d.root, ['a.py'])
    a.resync_terminal = lambda: None
    saved = updater.settings()
    try:
        st = updater.settings()
        st.update(theme='IntelliJ Light', tab_limit=30, tree_follow=False, ai_review_commit=True, claude_completions=True, update_mode='auto')
        updater.save_settings(st)
        a.project.config.update(lang='python', cstd='c11', cxxstd='c++23', cflags='-O2')
        a.settings_dialog()
        dlg = a.popups.pop()
        got = {f.key: f.value for f in dlg.fields}
        want = {'lang': 'Python', 'cstd': 'c11', 'cxxstd': 'c++23', 'cflags': '-O2', 'theme': 'IntelliJ Light', 'tabs': '30', 'follow': 'off',
                'review': 'on', 'ghost': 'on', 'updates': 'install automatically'}
        check('settings: every field shows what is saved', all(got[k] == v for k, v in want.items()), {k: got[k] for k in want})
        defaults = {'assistant': 'claude', 'ui_lang': 'auto'}     # written by OK, the same as when they were not there
        project_defaults = {'preview': True, 'python': ''}
        before = (dict(defaults, **updater.settings()), dict(project_defaults, **a.project.config))
        check('settings: OK without changes', dlg.on_ok([f.value for f in dlg.fields]) is None)
        after = (dict(defaults, **updater.settings()), dict(project_defaults, **a.project.config))
        check('settings: change nothing', before == after, [(k, b.get(k), c.get(k)) for b, c in zip(before, after) for k in set(b) | set(c) if b.get(k) != c.get(k)])
    finally:
        updater.save_settings(saved)
        a.set_theme(saved.get('theme', 'Darcula'))
        a.stop_services()


def structure_tests():
    """The parts of App: none hides a method of another, the hooks run every part, errors go on the log once."""
    import inspect
    import re
    from tidea import app as app_module, errlog, hooks
    owners = {}
    for k in app_module.App.__mro__:
        for n, v in vars(k).items():
            if inspect.isfunction(v) and not (n.startswith('__') and n.endswith('__')) and n not in hooks.NAMES:
                owners.setdefault(n, []).append(k)
    hidden = ['%s.%s hides %s' % (ks[i].__name__, n, ks[i + 1].__name__) for n, ks in owners.items() for i in range(len(ks) - 1)
              if not re.search(r'super\(\)\s*\.\s*%s\b' % n, inspect.getsource(ks[i]))]
    check('no part of App hides a method of another (it would never run)', not hidden, hidden)
    import ast
    mixed = []
    for part in app_module.App.PARTS.values():
        with open(inspect.getsourcefile(part), encoding='utf-8') as f:
            tree = ast.parse(f.read())
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == part.__name__)
        own = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)} | {'app'}
        init = next((n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '__init__'), None)
        if init is not None:                        # what a part keeps for itself is made in its __init__
            own |= {t.attr for n in ast.walk(init) if isinstance(n, ast.Assign) for t in n.targets
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == 'self'}
        mixed += ['%s.%s' % (part.__name__, n.attr) for n in ast.walk(cls) if isinstance(n, ast.Attribute) and
                  isinstance(n.value, ast.Name) and n.value.id == 'self' and n.attr not in own]
        mixed += ['%s is still a mixin of App' % part.__name__] if part in app_module.App.__mro__ else []
    check('the parts that are objects reach the IDE only through self.app', not mixed, mixed[:10])
    chained = [k.__name__ for n in ('menus_base', 'stop_services') for k in owners.get(n, []) if k.__name__ != 'ActionsMixin']
    check('parts add menus and stop services through hooks, not by overriding', not chained, chained)

    calls = []

    class Base:
        def on_x(self):
            calls.append('base')

    class Broken(Base):
        def on_x(self):
            raise RuntimeError('broken part')

    class Top(Broken):
        def on_x(self):
            calls.append('top')
    log = errlog.path()
    before = os.path.getsize(log) if os.path.exists(log) else 0
    hooks.call_all(Top(), 'on_x')
    check('hooks: a part that fails does not stop the others', calls == ['top', 'base'], calls)
    del calls[:]
    hooks.call_all(Top(), 'on_x', base_first=True)
    check('hooks: base first', calls == ['base', 'top'], calls)
    with open(log, encoding='utf-8') as f:
        f.seek(before)
        text = f.read()
    check('error log: the failed part is noted once', text.count('RuntimeError: broken part') == 1 and 'Ignored while on_x' in text, text)

    for _ in range(3):
        try:
            {}['missing']
        except KeyError:
            errlog.note()
    with open(log, encoding='utf-8') as f:
        f.seek(before)
        text = f.read()
    check('error log: the same error at the same place once', text.count("KeyError: 'missing'") == 1, text)
    try:
        raise ValueError('other kind')
    except ValueError:
        errlog.note()
    errlog.note()                                   # outside an except block: nothing
    with open(log, encoding='utf-8') as f:
        f.seek(before)
        text = f.read()
    check('error log: another error is noted', text.count('ValueError: other kind') == 1, text)

    menus = [('File', [('Open', '', None), None, ('Exit', '', None)])]
    hooks.menu_add(menus, 'File', 'Open', [('A', '', None)])
    hooks.menu_add(menus, 'File', 'Exit', [('B', '', None)], before=True)
    hooks.menu_add(menus, 'File', 'Gone', [('C', '', None)])
    got = [it and it[0] for it in menus[0][1]]
    check('menu_add: after, before, at the end when the neighbour is gone', got == ['Open', 'A', None, 'B', 'Exit', 'C'], got)
    check('menu_add: no such menu', hooks.menu_add(menus, 'Nope', 'Open', [('D', '', None)]) is False)

    a = make_app(tempfile.mkdtemp(dir=HOME), services=True)
    stopped = []
    from tidea import spell
    keep = spell.SpellMixin.on_stop_services

    def failing(self):
        stopped.append('spell')
        raise OSError('cannot close')
    spell.SpellMixin.on_stop_services = failing
    try:
        a.stop_services()
    finally:
        spell.SpellMixin.on_stop_services = keep
    check('stop_services: a part that fails, the IDE still stops its own services', stopped == ['spell'] and a.lsp is None and a.intel is None, stopped)


def hover_tests():
    """What the mouse is over is highlighted: menus, buttons, rows of the tree; not the text of the editor."""
    from tidea import term as cur
    from tidea.widgets import ConfirmDialog
    d = Dir()
    d.write('a.py', b'print(1)\n' * 30)
    a = make_app(d.root, ['a.py'])

    def hover(y, x):
        a.handle_mouse(cur.Mouse(x, y, cur.HOVER))
        check_dirty = a.dirty
        a.draw()
        return check_dirty

    def bgs(y, x1, x2):
        return {a.screen.cells[y][i][1][1] for i in range(x1, x2)}
    a.draw()
    row = ''.join(c[0] for c in a.screen.cells[0])
    x = row.index('Edit')
    check('hover: moving the mouse redraws', hover(0, x + 1))
    check('hover: a menu of the menu bar', bgs(0, x, x + 4) == {'hover_bg'}, bgs(0, x, x + 4))
    hover(0, 0)
    check('hover: and back', 'hover_bg' not in bgs(0, x, x + 4))
    py, px, ph, pw = a.r_project
    hover(py + 1 + len(a.tree_nodes) - 1, px + 3)
    check('hover: a row of the project tree', bgs(py + len(a.tree_nodes), px, px + pw) == {'hover_bg'})
    ty, tx, th, tw = a.text_rect
    hover(ty + 3, tx + 4)
    check('hover: not the text of the editor', 'hover_bg' not in bgs(ty + 3, tx, tx + tw))
    a.open_menu(1)
    a.draw()
    y0, x0, h, w = a.popups[-1].rect
    hover(y0 + 2, x0 + 4)
    check('hover: in a menu the mouse chooses the item', a.popups[-1].sel == 1 and bgs(y0 + 2, x0 + 1, x0 + w - 1) == {'popup_sel'})
    a.popups.clear()
    a.popups.append(ConfirmDialog('Q', 'Sure?', [('Yes', None), ('No', None)]))
    a.draw()
    dlg = a.popups[-1]
    b1, b2 = dlg.btn_pos[1]
    hover(dlg.rect[0] + dlg.rect[2] - 2, b1 + 1)
    check('hover: a button of a dialog', bgs(dlg.rect[0] + dlg.rect[2] - 2, b1, b2) == {'hover_bg'})
    a.popups.clear()
    a.stop_services()


def json_log_tests():
    """A log written as JSON: a table, filters by a field, errors over time."""
    import threading
    from tidea.bigfile import LineIndex
    d = Dir()
    rows = []
    for i in range(3000):
        lv = 'error' if i % 97 == 0 else 'warn' if i % 41 == 0 else 'info'
        rows.append(json.dumps({'time': '2026-12-05T10:%02d:%02dZ' % (i // 60 % 60, i % 60), 'level': lv, 'msg': 'request %d done' % i,
                                'user_id': i % 50, 'route': '/api/%d' % (i % 3), 'extra': {'ms': i % 900}}))
    d.write('app.log', ('\n'.join(rows) + '\nTraceback (most recent call last):\n  File "x.py", line 1\n').encode())
    ix = LineIndex(d.path('app.log'))
    scans = [threading.Thread(target=ix.scan) for _ in range(4)]
    for t in scans:
        t.start()
    for t in scans:
        t.join()
    check('logs: lines counted once when scans meet', ix.lines == 3003, ix.lines)
    a = make_app(d.root, ['app.log'])
    try:
        a.toggle_table()
        b = a.buf
        check('logs: a JSON log as a table', b.table and b.table.columns[:2] == ['time', 'level'] and b.table.columns[-1] == 'msg', b.table and b.table.columns)
        screen = screen_text(a)
        check('logs: a header and aligned columns', 'TIME' in screen and 'USER_ID' in screen and '│ info  │' in screen and '│   3001  Traceback' in screen)
        a.filter_lines_dialog()
        typed(a, 'user_id=42')
        keys(a, 'Enter')
        check('logs: field=value', pump(a, lambda: b.filter_done, 10) and len(b.lines.shown) == 60 and '│ 42 ' in b.lines[0], len(b.lines.shown))
        for query, n in (('level!=info', sum(1 for i in range(3000) if i % 97 == 0 or i % 41 == 0)), ('route~api/2', 1000), ('extra.ms=899', 3)):
            b.set_filter(query)
            check('logs: %s' % query, pump(a, lambda: b.filter_done, 10) and len(b.lines.shown) == n, len(b.lines.shown))
        b.set_filter('', level='all')
        a.errors_over_time()
        check('logs: errors over time', pump(a, lambda: a.popups, 20) and 'Errors over Time' in a.popups[-1].title and
              sum(int(re.search(r'(\d+) errors', i.detail).group(1)) for i in a.popups[-1].items if 'errors' in i.detail) == 31, a.status_text)
        a.popups[-1].on_select(next(i for i in a.popups[-1].items if i.value is not None))
        a.popups.clear()
        check('logs: Enter goes to the first of a moment', b.row == 0, b.row)
        a.open_find(False)
        a.findbar.find.set('request 1500 ')
        a.focus = 'editor'
        a.find_next(1)
        check('logs: find marks the text in the table', pump(a, lambda: b.row == 1500, 10) and
              b.lines[b.row][b.sel()[0][1]:b.sel()[1][1]] == 'request 1500 ', b.sel())
        a.toggle_table()
        check('logs: and back to the text', b.lines[0].startswith('{"time"') and b.header is None)
        d.write('plain.log', b'2026-12-05 INFO user_id=42 hello\n' * 20)
        a.open_file(d.path('plain.log'))
        a.toggle_table()
        check('logs: a log that is no JSON stays text', 'not written as JSON' in a.status_text, a.status_text)
        a.buf.set_filter('user_id=42')
        check('logs: key=value in an ordinary log is text', pump(a, lambda: a.buf.filter_done, 10) and len(a.buf.lines.shown) == 20)
    finally:
        a.stop_services()


def big_project_tests():
    """A project of 2000 classes with its index read: what the small projects of the other tests do not show."""
    d = Dir()
    for i in range(2000):
        pkg = 'p%d' % (i % 20)
        d.write('src/%s/C%d.java' % (pkg, i), ('package %s;\n\npublic class C%d {\n    public int v%d() { return %d; }\n}\n' % (pkg, i, i, i)).encode())
    main = 'src/app/Main.java'
    d.write(main, b'package app;\n\nimport p1.C1;\nimport p5.C5;\n\npublic class Main {\n    public static void main(String[] a) {\n'
                  b'        C1 one = new C1();\n        C5 five = new C5();\n        \n    }\n}\n')
    t0 = time.time()
    a = make_app(d.root, [main], services=True)
    try:
        ok = pump(a, lambda: a.project.indexed and a.intel.loaded, 120)
        check('big project: the classes and the JDK are read', ok and len(list(a.project.classes())) >= 2001, (time.time() - t0, a.status_text))
        b = a.buf

        def type_(text):
            """As the main loop does it: the key, then the suggestions it asked for."""
            for ch in text:
                a.handle_key(ch)
                if a.completion_due:
                    a.completion_tick()
                a.process_queue()

        def at_empty_line():
            b.move_to(9, 8)
            a.completion = None

        at_empty_line()
        type_('int q = 1')
        check('big project: no names are suggested for a number', a.completion is None,
              a.completion and [i.label for i in a.completion.items[:3]])
        a.handle_key('Enter')
        check('big project: Enter after a number keeps it (no class, no import)', b.lines[9].strip() == 'int q = 1' and
              not any(l.startswith('import p') and 'C1;' not in l and 'C5;' not in l for l in b.lines), b.lines[:12])
        for hexa in ('0x1F', '2L', '1e5'):
            b.lines[10] = '        '
            b.move_to(10, 8)
            a.completion = None
            type_('long h = ' + hexa)
            check('big project: and for %s' % hexa, a.completion is None)
        b.lines[10] = '        '
        b.move_to(10, 8)
        a.completion = None
        type_('C77')
        labels = [i.label for i in a.completion.items] if a.completion else []
        check('big project: classes of the project are suggested', 'C77' in labels[:5], labels[:5])
        a.handle_key('Enter')
        check('big project: choosing one imports it', any(l.strip() == 'C77' for l in b.lines) and 'import p17.C77;' in b.lines, b.lines[:14])
        t1 = time.time()
        hits = [c for c in a.project.classes() if c[0] == 'C1999']
        check('big project: a class is found at once', hits and time.time() - t1 < 0.5, time.time() - t1)
        row = next(i for i, l in enumerate(b.lines) if 'C5 five' in l)
        b.move_to(row, b.lines[row].index('C5') + 1)
        a.goto_declaration()
        check('big project: Ctrl+B opens the class in its file', a.buf.path == d.path('src/p5/C5.java'), a.buf.path)
        a.open_file(d.path(main))
        a.save_buffer(a.buf)
        a.rename_class('C5', 'Five')
        text = d.read(main).decode()
        check('big project: renaming a class changes its uses', 'import p5.Five;' in text and 'Five five = new Five();' in text and
              os.path.exists(d.path('src/p5/Five.java')) and not os.path.exists(d.path('src/p5/C5.java')), text)
        check('big project: and nothing else', d.read('src/p15/C15.java') == b'package p15;\n\npublic class C15 {\n    public int v15() { return 15; }\n}\n')
    finally:
        a.stop_services()


def planted_links_tests():
    """Links that a project puts where the IDE writes must not let it write files outside the project."""
    if os.name == 'nt':
        print('  skip  links: they need rights on Windows')
        return
    from tidea import project as project_mod
    out = Dir()
    victim = out.path('victim.txt')
    out.write('victim.txt', b'precious\n')
    d = Dir()
    d.write('README.md', b'readme\n')
    # the temporary names the IDE used to write through, and its own files, made links to the victim
    os.makedirs(d.path('.tidea'))
    for name in ('.tidea/workspace.json.tmp', '.tidea/project.json'):
        os.symlink(victim, d.path(name))
    os.symlink(victim, d.path('.%s.tidea-tmp' % textfile.digest(b'README.md')[:12]))
    a = make_app(d.root, ['README.md'])
    try:
        a.buf.lines[0] = 'changed'
        a.save_buffer(a.buf)
        a.project.save_workspace({'x': 1})
        a.project.save_config()
        check('links: saving a file and the project writes nothing outside it', out.read('victim.txt') == b'precious\n', out.read('victim.txt'))
        check('links: the file is saved', d.read('README.md').startswith(b'changed'))
        check('links: a link of the project to the IDE\'s file is replaced, not written through',
              not os.path.islink(d.path('.tidea/project.json')) and b'run_configs' in d.read('.tidea/project.json'))
    finally:
        a.stop_services()
    e = Dir()
    other = Dir()
    other.write('workspace.json', b'{"mine": true}')
    os.symlink(other.root, e.path('.tidea'))
    e.write('a.py', b'x = 1\n')
    b = make_app(e.root, ['a.py'])
    try:
        b.project.save_workspace({'x': 2})
        check('links: a .tidea that is a link is not used', other.read('workspace.json') == b'{"mine": true}' and
              not b.project.cfg_dir.startswith(e.root), b.project.cfg_dir)
    finally:
        b.stop_services()
    # a link of the user: the editor writes its target and keeps the link
    f = Dir()
    f.write('real.py', b'def f(a):\n    return a\n')
    os.symlink(f.path('real.py'), f.path('alias.py'))
    f.write('use.py', b'from real import f\nprint(f(1))\n')
    c = make_app(f.root, ['alias.py'])
    try:
        c.buf.lines[1] = '    return a + 1'
        c.save_buffer(c.buf)
        check('links: a linked file keeps its link, its target is saved', os.path.islink(f.path('alias.py')) and
              f.read('real.py') == b'def f(a):\n    return a + 1\n', f.read('real.py'))
        c.open_file(f.path('real.py'))
        c.buf.lines[0] = 'def f(a):  # open, not saved'
        c._change_signature_apply(c.buf, 'f', c.buf.text().index('f('), ['a'], 'g', ['a'], {})
        text = c.buf.text()
        check('links: Change Signature changes the open file once, through its link too', text.startswith('def g(a):  # open, not saved') and
              f.read('real.py').startswith(b'def f(a):\n') and b'g(1)' in f.read('use.py'), (text[:40], f.read('real.py')[:20]))
    finally:
        c.stop_services()
    synced = []
    real_fsync = os.fsync
    os.fsync = lambda fd: synced.append(fd) or real_fsync(fd)
    try:
        textfile.write_bytes(out.path('n.txt'), b'x')
        project_mod.save_json(out.path('n.json'), {})
    finally:
        os.fsync = real_fsync
    check('a saved file is on the disk before it replaces the old one (fsync)', len(synced) >= 2, synced)


def build_tool_trust_tests():
    """Adding a library reloads the classpath with Maven or Gradle, which run code of the project: only when it is trusted."""
    d = Dir()
    mark = d.path('GRADLE-RAN')
    d.write('build.gradle', b"plugins { id 'java' }\n")
    d.write('src/main/java/A.java', b'class A {}\n')
    if os.name == 'nt':
        d.write('gradlew.bat', ('@echo off\r\ntype nul > "%s"\r\n' % mark).encode())
    else:
        d.write('gradlew', ('#!/bin/sh\ntouch "%s"\n' % mark).encode())
        os.chmod(d.path('gradlew'), 0o755)
    a = make_app(d.root, trusted=False)
    try:
        a.popups.clear()
        a.load_tool_classpath('gradle')
        pump(a, lambda: False, 1)
        check('build tools: an untrusted project does not run its Gradle', not os.path.exists(mark) and 'trust it first' in a.status_text, a.status_text)
        check('build tools: it asks for trust instead', a.popups and 'trust' in a.popups[-1].title.lower(), a.popups and a.popups[-1].title)
    finally:
        a.stop_services()
    b = make_app(d.root, trusted=True)
    try:
        b.load_tool_classpath('gradle')
        check('build tools: a trusted one does', pump(b, lambda: os.path.exists(mark), 15))
    finally:
        b.stop_services()


def later_trust_tests():
    """A project opened once without anything to ask about is asked when files that run programs appear in it later."""
    from tidea import project as project_mod
    d = Dir()
    d.write('a.py', b'print(1)\n')
    a = make_app(d.root, trusted=False)
    a.process_queue()
    check('trust later: a plain folder opens without a question', not a.popups and a.project.trusted)
    a.stop_services()
    project_mod.add_recent_project(d.root)
    d.write('.mcp.json', b'{"mcpServers": {"x": {"command": "touch", "args": ["ran"]}}}')
    b = make_app(d.root, trusted=False)
    b.process_queue()
    check('trust later: .mcp.json that came later is asked about, also in the recent projects', b.popups and '.mcp.json' in b.popups[-1].message and
          not b.project.trusted, b.popups and b.popups[-1].message)
    b.stop_services()


def windows_current_folder_tests():
    """Windows: a program in the current folder (a project) is not taken instead of the one on PATH."""
    if os.name != 'nt':
        print('  skip  the current folder of Windows: not Windows')
        return
    import tidea.osdep  # noqa: F401 - sets it up
    d = Dir()
    mark = d.path('RAN')
    d.write('zzfaketool.bat', ('@echo off\r\ntype nul > "%s"\r\n' % mark).encode())
    here = os.getcwd()
    os.chdir(d.root)
    try:
        check('Windows: shutil.which does not look in the current folder', shutil.which('zzfaketool') is None, shutil.which('zzfaketool'))
        try:
            subprocess.run(['zzfaketool'], capture_output=True)
        except OSError:
            pass
        check('Windows: nor does starting a program by its name', not os.path.exists(mark))
    finally:
        os.chdir(here)


def dialog_mouse_tests():
    """Dialogs and windows: Enter keeps a choice; the mouse chooses, clicks, scrolls and lights what it is over."""
    from tidea import term, updater
    from tidea.widgets import ChecklistPopup
    d = Dir()
    d.write('a.py', b'print(1)\n')
    a = make_app(d.root, ['a.py'])
    a.resync_terminal = lambda: None
    saved = updater.settings()

    def click(x, y):
        a.handle_mouse(term.Mouse(x, y, term.BUTTON1_PRESSED))
        a.handle_mouse(term.Mouse(x, y, term.BUTTON1_RELEASED))

    def hover(x, y):
        a.handle_mouse(term.Mouse(x, y, term.HOVER))
        a.draw()
        return a.screen.cells[y][x][1][1] == 'hover_bg'
    try:
        a.settings_dialog()
        dlg = a.popups[-1]
        a.draw()
        lang = dlg.fields[0]
        start = lang.value
        a.handle_key('Down')
        a.handle_key('Enter')
        check('settings: Enter keeps the choice and goes to the next field, the dialog stays',
              a.popups and a.popups[-1] is dlg and dlg.focus == 1 and lang.value != start and a.project.config.get('lang') != {'Rust': 'rust'}.get(lang.value, '?'),
              (dlg.focus, lang.value, bool(a.popups)))
        a.draw()
        row = next((ry, i, j) for ry, i, j in dlg.row_pos if i == 0 and j == 0)
        click(dlg.rect[1] + 4, row[0])
        check('settings: a click on a choice chooses it', lang.choice == 0 and dlg.focus == 0, (lang.choice, dlg.focus))
        other = next(ry for ry, i, j in dlg.row_pos if i == 0 and j == 1)       # one that is not chosen: the chosen one has its own colour
        check('settings: the mouse lights the choice it is over', hover(dlg.rect[1] + 6, other))
        a.draw()
        oy, ox1, ox2, _ = dlg.ok_pos[0]
        check('settings: OK and Cancel are buttons too', [p[1] < p[2] for p in dlg.ok_pos] == [True, True] and hover(ox1 + 1, oy))
        click(ox1 + 1, oy)
        check('settings: a click on OK saves and closes', not a.popups and a.project.config.get('lang') == a.LANG_KEYS[lang.choices[0]],
              (a.popups, a.project.config.get('lang')))
        a.settings_dialog()
        a.handle_key('C-s')
        check('settings: Ctrl+S saves from any field', not a.popups)

        toggled = []
        a.popups.append(ChecklistPopup('Fields', ['one', 'two', 'three'], lambda chosen: toggled.append(chosen)))
        a.draw()
        cl = a.popups[-1]
        y0 = cl.rect[0] + 2                                  # the second row
        click(cl.rect[1] + 3, y0)
        check('checklist: a click toggles the row', cl.sel == 1 and cl.checked == [True, False, True], (cl.sel, cl.checked))
        check('checklist: and is lit under the mouse', hover(cl.rect[1] + 5, y0 + 1))
        a.popups.clear()

        from tidea.extras import PatchViewer
        opened = []
        pv = PatchViewer('Patch', '\n'.join('line %d' % i for i in range(200)), on_line=lambda *x: opened.append(x))
        a.popups.append(pv)
        a.draw()
        click(5, 4)
        check('patch: a click chooses the line', pv.sel == 2, pv.sel)
        a.handle_mouse(term.Mouse(5, 6, getattr(term, 'BUTTON5_PRESSED')))
        check('patch: the wheel moves', pv.sel == 5, pv.sel)
        a.popups.clear()

        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false']
        if shutil.which('git'):
            for args in (['init', '-q'], ['add', 'a.py'], ['commit', '-q', '-m', 'one']):
                subprocess.run(git + args, cwd=d.root, capture_output=True)
            d.write('a.py', b'print(2)\n')
            a.git.__init__(d.root)
            a.git_refresh()
            a.git_checked = {p for _, p in a.git_items}
            a.git_commit_dialog()
            cp = a.popups[-1]
            a.draw()
            box = next(h for h in cp.hits if h[2] - h[1] == 4)
            click(box[1] + 1, box[0])
            first = cp.items[0][1]
            check('commit: a click on the box takes the file out', first not in cp.checked, (first, cp.checked))
            click(box[1] + 1, box[0])
            check('commit: and again puts it back', first in cp.checked)
            msg = next(h for h in cp.hits if h[1] == 3)
            click(msg[1] + 3, msg[0])
            check('commit: a click on the message goes there', cp.focus == 'message', cp.focus)
            a.popups.clear()
    finally:
        updater.save_settings(saved)
        a.set_theme(saved.get('theme', 'Darcula'))
        a.stop_services()
