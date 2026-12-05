#!/usr/bin/env python3
"""Editor tests: saving, encodings, conflicts with other programs, undo, carets, recovery — in a real App without a terminal.
Run: python3 tests/editor_tests.py   (tests/run_tests.py runs it too)"""
import json
import os
import random
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback

from harness import HOME, keys, make_app, screen_text, typed

import translation_tests

from tidea import textfile
from tidea.buffer import Buffer

FAILS = []


def check(name, cond, info=''):
    print(('  ok    ' if cond else '  FAIL  ') + name + ('   ' + repr(info) if info != '' and not cond else ''))
    if not cond:
        FAILS.append(name)


class Dir:
    """A temporary project folder."""

    def __init__(self, **files):
        self.root = os.path.realpath(tempfile.mkdtemp(dir=HOME))

    def path(self, name):
        return os.path.join(self.root, *name.split('/'))

    def write(self, name, data):
        p = self.path(name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as f:
            f.write(data)
        return p

    def read(self, name):
        with open(self.path(name), 'rb') as f:
            return f.read()


def press(app, label):
    """Press a button of the top dialog."""
    d = app.popups.pop()
    next(fn for text, fn in d.buttons if text.startswith(label))()


def idle(app):
    """The user has not touched the keyboard for a minute."""
    app.last_activity = time.time() - 60
    app._last_autosave_check = app._last_recovery = 0
    app.autosave_tick()


# ================================================================ files on disk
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


# ================================================================ editing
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


# ================================================================ highlighting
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


# ================================================================ Vim mode
VIM = [   # text with | at the caret, keys, result (checked against Neovim)
    ('one |two three', 'dw', 'one |three'), ('one |two', 'dw', 'one| '), ('|one two three', '2dw', '|three'), ('o|ne two', 'cwX^', 'o|X two'),
    ('one t|wo three', 'diw', 'one | three'), ('one t|wo three', 'daw', 'one |three'), ('f(a, |b) x', 'di(', 'f(|) x'), ('f(a, |b) x', 'ca(Q^', 'f|Q x'),
    ('x = "a |b" y', 'ci"z^', 'x = "|z" y'), ('a|bc', 'x', 'a|c'), ('ab|c', 'x', 'a|b'), ('|abcdef', '3x', '|def'), ('a|bc', 'rz', 'a|zc'),
    ('|a\nb\nc', 'dd', '|b\nc'), ('a\nb\n|c', 'dd', 'a\n|b'), ('|a\nb\nc', '2dd', '|c'), ('|a\nb', 'ddp', 'b\n|a'), ('a\n|b', 'ddP', '|b\na'),
    ('|a\nb\nc', 'dj', '|c'), ('a\nb\n|c', 'dk', '|a'), ('|only', 'dd', '|'), ('a |b c', 'D', 'a| '), ('a |b c', 'Cz^', 'a |z'),
    ('|a b', 'yiwP', '|aa b'), ('|ab', 'yyp', 'ab\n|ab'), ('|a\nb', 'yjP', '|a\nb\na\nb'), ('|a\n  b', 'J', 'a| b'), ('|a\nb\nc', '3J', 'a b| c'),
    ('|abc', '~~', 'AB|c'), ('a |word', 'gUiw', 'a |WORD'), ('|AB c', 'guu', '|ab c'), ('|a\nb', '>>', '    |a\nb'), ('    |a', '<<', '|a'),
    ('|a b c d', 'dw.', '|c d'), ('|a a', 'cwX^w.', 'X |X'), ('|a\nb', 'Ax^j.', 'ax\nb|x'), ('|a', '3ix^', 'xx|xa'),
    ('|a', 'ox^', 'a\n|x'), ('|a', 'Ox^', '|x\na'), ('|a', '2ox^', 'a\nx\n|x'), ('|abc abc', 'fc', 'ab|c abc'), ('|abc abc', '2fc', 'abc ab|c'),
    ('|abc,d', 'dt,', '|,d'), ('a(|b(c)d)e', '%', 'a(b(c|)d)e'),
    ('|ab cd', 'yewviwp', 'ab a|b'), ('|a\nb', 'yyjVp', 'a\n|a'), ('|a b', 'xu', '|a b'), ('|a b', 'xxuu', '|a b'), ('|a b', 'dwu', '|a b'),
    ('|x\ny', '"ayyj"_dd"ap', 'x\n|x'), ('|foo a foo', '*', 'foo a |foo'), ('|a.b', 'qqxq@q', '|b'), ('|a\na\na', 'qqA!^jq2@q', 'a!\na!\na|!'),
    ('|<b>x</b>', 'fxcitQ^', '<b>|Q</b>'), ('{\n  |a\n  b\n}', 'di{', '{\n|}'), ('|a b', 'в$', '|') , ('|a b', 'чч', '|b'),
    ('|ab\nab\nab', '¤jjIx^', '|xab\nxab\nxab'), ('a|b\nab', '¤jd', '|a\na'), ('|ab\nc', '¤j$Ax^', '|abx\ncx'), ('|ab\nab', '¤jcX^', '|Xb\nXb'),
    ('|ab\ncd', '¤jy$p', 'ab|a\ncdc'), ('|ab\ncd', '¤jlrz', '|zz\nzz'), ('|abc\n\nabc', 'l¤jjd', 'a|c\n\nac'), ('|ab\ncd', '¤jlU', '|AB\nCD'),
    ('|a b\na b', '¤jIx^u', '|a b\na b'), ('|ab\nab\nab\nab', '¤jIx^jj.', 'xab\nxab\n|xab\nxab'),
    ('|a b\na a', ':%s/a/z/g\n', 'z b\n|z z'), ('|ab', ':s/\\(b\\)/x/\n', '|ab'), ('|ab', ':s/(b)/[\\1&]/\n', '|a[bb]'), ('|a\nb\nc', ':2\n', 'a\n|b\nc'),
    ('|a\nb\nc', ':2,3d\n', '|a'), ('|a\nb\nc', 'Vj:d\n', '|c'), ('|a b c', '/c\n', 'a b |c'), ('|c b c', '/c\nn', '|c b c'), ('|a b', 'i\n^', '\n|a b'),
]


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


# ================================================================ interactive rebase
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
        a.git_interactive_rebase()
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
    check('abort restores the branch', git('rev-parse', 'HEAD') == head and not a.rebase_in_progress(a.git))
    rebase('M-Down', 'Enter')
    for _ in range(4):
        if not a.rebase_in_progress(a.git):
            break
        d.write('x.txt', b'merged %d' % _)
        git('add', '.')
        a.popups.clear()
        a.git_interactive_rebase()
        press(a, 'Continue')
    check('continue after resolving', not a.rebase_in_progress(a.git) and subjects()[:2] == ['one', 'two'], subjects())
    git('checkout', '-q', '-b', 'side', 'HEAD~1')
    commit('s.txt', 's')
    git('checkout', '-q', '-')
    git('merge', '-q', '--no-edit', 'side')
    a.popups.clear()
    a.git_interactive_rebase()
    check('merges are not flattened', not a.popups and 'merge' in a.status_text)


# ================================================================ speed
def pump(a, until, timeout=10):
    """Run the main loop without keys until something is true."""
    t = time.time()
    while time.time() - t < timeout:
        a.process_queue()
        a.overlay_tick()
        a.draw()
        if until():
            return True
        time.sleep(0.02)
    return False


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
    for ch in 'abcdefghij':
        t = time.time()
        keys(a, ch)
        a.draw()
        times.append(time.time() - t)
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
        calls, loaded = 0, True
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


# ================================================================ big projects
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


# ================================================================ output: terminal, run console
def output_tests():
    from tidea.javatools import Console
    from tidea.terminal import TermEmu

    def text(con):
        return [''.join(t for _, t in line) for line in con.snapshot()]
    c = Console()
    c.write('first\r')
    c.write('\nsecond\n')
    check('a line break split between two portions', text(c) == ['first', 'second'], text(c))
    c = Console()
    c.write('10%\r')
    first = text(c)
    c.write('20%\r')
    second = text(c)
    c.write('\n')
    check('progress lines are shown and replaced', (first, second, text(c)) == (['10%'], ['20%'], ['20%']), (first, second, text(c)))
    c = Console()
    c.write('out\r', 'out')
    c.write('err\n', 'err')
    c.write('\n', 'out')
    check('output and errors do not eat each other', 'outerr' in text(c)[0], text(c))

    d = Dir()
    d.write('a.txt', b'x')
    a = make_app(d.root, ['a.txt'])
    t = time.time()
    for _ in range(640):
        a.run_console.write('a' * 8192)
    a.run_console.write('END')
    a.bottom_visible, a.bottom_tab = True, 'Run'
    for _ in range(5):
        screen = screen_text(a)
    check('a line of 5 MB', time.time() - t < 2 and 'aaaEND' in screen, time.time() - t)

    class Slow(TermEmu):                # one character at a time: what the fast path has to equal
        def _put_run(self, chars):
            for ch in chars:
                self._put(ch)
    parts = ['a', 'hello world ', 'Привет', 'x' * 37, '┌──┐', '日本', '🙂', 'e\u0301', '\n', '\r\n', '\r', '\b', '\t', '\x1b[31m', '\x1b[0m', '\x1b[K',
             '\x1b[1K', '\x1b[J', '\x1b[H', '\x1b[3;5H', '\x1b[2P', '\x1b[3@', '\x1b[4X', '\x1b[2L', '\x1b[M', '\x1b[2;4r', '\x1b[r', '\x1b[?7l', '\x1b[?7h',
             '\x1b[?1049h', '\x1b[?1049l', '\x1b[5C', '\x1b[3D', '\x1b[A', '\x1b(0', '\x1b(B', 'lqk', '\x1b7', '\x1b8', '\x1bM', '\x1b[3b', '\x1b', '[']
    rnd, bad = random.Random(3), None
    for _ in range(3000):
        size = rnd.choice([(5, 3), (10, 4), (40, 6)])
        fast, slow = TermEmu(*size, scrollback=8), Slow(*size, scrollback=8)
        seq = [''.join(rnd.choice(parts) for _ in range(rnd.randrange(1, 9))) for _ in range(4)]
        for s in seq:
            fast.feed(s)
            slow.feed(s)
        if (fast.main, fast.alt, fast.row, fast.col, fast.wrap_pending) != (slow.main, slow.alt, slow.row, slow.col, slow.wrap_pending):
            bad = (size, seq)
    check('terminal: runs of text equal single characters', bad is None, bad)
    e = TermEmu(20, 3)
    e.feed('日本\rab')
    check('terminal: text over a wide character', ''.join(c[0] for c in e.main[0]) == 'ab本', e.main[0])
    e = TermEmu(120, 20)
    t = time.time()
    e.feed('some text line here\r\n' * 50000)
    check('terminal: a megabyte of output', time.time() - t < (6 if os.environ.get('CI') else 2), time.time() - t)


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
    check('settings: the disk is not read for every question', len(reads) < 10, len(reads))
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
    import ast
    from tidea import javatools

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


def database_tests():
    """The clients of the servers are stand-ins that answer like the real ones."""
    from tidea import tools
    if os.name == 'nt':
        return
    bins, d = Dir(), Dir()
    fake = """#!%s
import os, sys
sql = ' '.join(sys.argv)
open(sys.argv[0] + '.log', 'a').write(os.environ.get('MYSQL_PWD', '') + ' ' + sql + '\\n')
for key, answer in %r:
    if key in sql:
        if key == 'BAD':
            sys.exit(answer)
        sys.stdout.write(answer)
        break
"""
    xml = '<?xml version="1.0"?>\n<resultset statement="x" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">%s</resultset>'
    os.chmod(bins.write('mysql', (fake % (sys.executable, [
        ('table_name', xml % '<row><field name="n">my`table</field><field name="t">BASE TABLE</field></row>'), ('INSERT', xml % '<row><field name="rows affected">2</field></row>'),
        ('CREATE', ''), ('EMPTY', xml % ''), ('BAD', 'ERROR 1064 (42000): syntax'), ('', xml % '<row><field name="a">1 &lt; 2\x01</field><field name="b" xsi:nil="true" /></row>')])).encode()), 0o755)
    os.chmod(bins.write('psql', (fake % (sys.executable, [('INSERT', 'INSERT 0 1\n'), ('EMPTY', 'id\n'), ('-w', 'id,text\n1,"two\nlines, and ""quotes"""\n2,NULL\n')])).encode()), 0o755)
    real = shutil.which
    tools.shutil.which = lambda n, *a, **k: {'mariadb': None, 'mysql': bins.path('mysql'), 'psql': bins.path('psql')}[n] if n in ('mariadb', 'mysql', 'psql') else real(n, *a, **k)
    try:
        url = 'mysql://me:p%40ss@host:3307/shop'
        check('MySQL: rows', tools.mysql_query(url, 'SELECT') == (['a', 'b'], [['1 < 2\ufffd', 'NULL']], ''), tools.mysql_query(url, 'SELECT'))
        line = bins.read('mysql.log').decode().split('\n')[0]
        check('MySQL: the address', line.startswith('p@ss ') and all(x in line for x in ('--host=host', '--port=3307', '--user=me', '--database=shop')) and 'p@ss' not in line[5:], line)
        check('MySQL: other answers', tools.mysql_query(url, 'INSERT x;') == (['rows affected'], [['2']], '') and tools.mysql_query(url, 'CREATE')[2] == 'OK' and
              tools.mysql_query(url, 'EMPTY')[2] == '0 rows')
        try:
            tools.mysql_query(url, 'BAD')
            check('MySQL: errors', False)
        except RuntimeError as e:
            check('MySQL: errors', '1064' in str(e))
        check('PostgreSQL: commas, line ends and NULL', tools.psql_query('db', 'SELECT') == (['id', 'text'], [['1', 'two\nlines, and "quotes"'], ['2', 'NULL']], ''), tools.psql_query('db', 'SELECT'))
        check('PostgreSQL: no rows, and changes', tools.psql_query('db', 'EMPTY') == (['id'], [], '') and tools.psql_query('db', 'INSERT')[2] == 'INSERT 0 1')
        a = make_app(d.root)
        a.db_add()
        f = a.popups[-1].fields
        f[1].choice, f[2].edit.text = 2, 'host/db'
        keys(a, 'Enter')
        check('MySQL: a wrong address', a.popups and 'mysql://' in a.popups[-1].error)
        f[2].edit.text = 'mysql://me@host/shop'
        keys(a, 'Enter')
        check('MySQL: the tables are listed', pump(a, lambda: len(a.lists['Database']) == 2), a.lists['Database'])
        a.list_sel['Database'] = 1
        a.database_key('Enter')
        check('MySQL: a table opens', pump(a, lambda: 'NULL' in str(a.lists['Database'])) and '`my``table`' in bins.read('mysql.log').decode(), a.lists['Database'])
    finally:
        tools.shutil.which = real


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
    b.trust_dialog()
    press(b, 'Trust')
    check('trust: everything is on', b.project.trusted and b.project.processor_flags() and b.project.config.get('python') == './evil' and b.buf.name == 'A.java',
          (b.project.trusted, b.project.processor_flags(), b.project.config, b.buf, b.status_text))
    b.stop_services()
    d = Dir()
    d.write('a.py', b'print(1)\n')
    a = make_app(d.root, trusted=False)
    a.process_queue()
    check('trust: no question about plain files', not a.popups and a.project.trusted)


def tests_on_save_tests():
    from tidea import autotest, languages
    d = Dir()
    for name, text in (('shop/cart.py', 'def total(a):\n    return sum(a)\n'), ('shop/other.py', 'x = 1\n'), ('tests/test_cart.py', 'from shop.cart import total\n\ndef test_sum():\n    assert total([1, 2]) == 3\n'),
                       ('tests/test_all.py', 'import shop.other\n\nclass TestX:\n    def test_x(self):\n        assert shop.other.x == 1\n'),
                       ('src/main/java/a/Calc.java', 'package a;\nclass Calc {}\n'), ('src/test/java/a/CalcTest.java', 'package a;\nclass CalcTest {}\n'),
                       ('go/m.go', 'package m\n'), ('go/n_test.go', 'package m\nfunc TestN(t *testing.T) {}\n'), ('js/sum.js', ''), ('js/sum.test.js', "test('adds', () => {});\n"),
                       ('r/lib.rs', '#[test]\nfn one() {}\n')):
        d.write(name, text.encode())
    a = make_app(d.root)
    p = a.project
    got = {n: [os.path.relpath(f, d.root).replace(os.sep, '/') for f in autotest.related(p, d.path(n))]
           for n in ('shop/cart.py', 'shop/other.py', 'tests/test_all.py', 'src/main/java/a/Calc.java', 'go/m.go', 'js/sum.js')}
    check('tests of a file', got == {'shop/cart.py': ['tests/test_cart.py'], 'shop/other.py': ['tests/test_all.py'], 'tests/test_all.py': ['tests/test_all.py'],
                                     'src/main/java/a/Calc.java': ['src/test/java/a/CalcTest.java'], 'go/m.go': ['go/n_test.go'], 'js/sum.js': ['js/sum.test.js']}, got)
    got = [autotest.selectors(fw, [d.path(n)]) for fw, n in (('junit', 'src/test/java/a/CalcTest.java'), ('gotest', 'go/n_test.go'), ('nodetest', 'js/sum.test.js'), ('cargo', 'r/lib.rs'))]
    check('their names', got == [['a.CalcTest'], ['TestN'], ['adds'], ['one']], got)
    check('the place of a failed test', autotest.pytest_id(d.root, 'tests.test_all.TestX', 'test_x[1]') == d.path('tests/test_all.py') + '::TestX::test_x')
    if not shutil.which('node') or languages.node_version(languages.node_exe()) < (20, 0):
        print('  skip  running them: no Node.js')
        return
    d = Dir()
    d.write('package.json', b'{}')
    d.write('sum.js', b'module.exports = (a, b) => a + b;\n')
    d.write('sum.test.js', b"const test = require('node:test');\ntest('adds', () => { if (require('./sum')(1, 2) !== 3) throw new Error('no'); });\n")
    d.write('b.test.js', b"const test = require('node:test');\ntest('other', () => {});\n")
    a = make_app(d.root, ['sum.js'])
    a.bottom_visible = False

    def save(text):
        a.buf.lines = text.split('\n') + ['']
        a.buf.touch()
        a.save_buffer(a.buf)

    def ticked(cond):
        def step():
            a._last_autosave_check = 0
            a.autosave_tick()
            return cond()
        return pump(a, step, 20)
    save('module.exports = (a, b) => a + b + 0;')
    check('off: nothing runs', not getattr(a, 'tests_due', None))
    a.toggle_tests_on_save()
    a.test_results = []
    save('module.exports = (a, b) => a + b + 0 + 0;')
    check('a save runs the tests of the file', ticked(lambda: a.test_results) and 'adds' in str(a.test_results) and 'other' not in str([r for r in a.test_results if r[2] == 'passed']), getattr(a, 'test_results', None))
    check('passed: no window opens', not a.bottom_visible and not a.tests_quiet)
    a.test_results = []
    save('module.exports = (a, b) => a - b;')
    check('a failed test opens the window', ticked(lambda: a.test_results) and a.bottom_visible and a.bottom_tab == 'Tests' and a.failed_tests(), getattr(a, 'test_results', None))
    a.open_file(d.path('b.test.js'))
    save("const test = require('node:test');\ntest('other', () => {});")
    old = a.test_results
    check('the failed test runs again with the next save', ticked(lambda: a.test_results is not old) and a.failed_tests() and 'other' in str(a.test_results), a.test_results)
    a.toggle_tests_on_save()
    save('x')
    check('switched off again', not a.tests_due)


def live_debug_tests():
    """Programs that run already: new code in Java, and attaching."""
    from tidea import languages, livedebug
    from tidea.javatools import java_bin
    d = Dir()
    code = 'public class Loop {\n    static int f(int n) {\n        return n + 1;\n    }\n    public static void main(String[] a) throws Exception {\n        for (int i = 0; i < 3000; i++) {\n            System.out.println("v" + f(0));\n            Thread.sleep(50);\n        }\n    }\n}\n'
    path = d.write('src/Loop.java', code.encode())
    a = make_app(d.root, ['src/Loop.java'], services=True)

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)

    def edit(old, new):
        a.buf.lines = a.buf.text().replace(old, new).split('\n')
        a.buf.touch()
    a.toggle_breakpoint(2)
    a.action_debug()
    check('new code: the program stops', pump(a, lambda: a.debug and a.debug.suspended, 60), a.status_text)
    a.debug.resume()
    pump(a, lambda: a.debug.suspended, 20)
    edit('n + 1', 'n + 70')
    a.action_build()
    check('new code: replaced', pump(a, lambda: 'new code' in a.status_text, 60), (a.status_text, a.lists['Build']))
    a.debug.resume()
    a.debug.state == 'running' and pump(a, lambda: a.debug.suspended, 20)
    check('new code: breakpoints stay', a.debug.suspended and a.debug.location == (path, 2), (a.debug.state, a.debug.location))
    a.toggle_breakpoint(2)
    a.debug.resume()
    check('new code: it runs', pump(a, lambda: 'v70' in text(), 20), text()[-100:])
    edit('static int f', 'static int g() { return 1; }\n    static int f')
    a.action_build()
    check('new code: a new method is explained', pump(a, lambda: 'inside methods' in a.status_text, 60), a.status_text)
    edit('n + 70', 'n + ;')
    a.action_build()
    check('new code: errors', pump(a, lambda: 'Build failed' in a.status_text, 60) and a.debug.active, a.status_text)
    last = text().count('v70')
    check('new code: the program goes on', pump(a, lambda: text().count('v70') > last, 20))
    a.debug.stop()
    pump(a, lambda: not a.debug.active, 20)

    def attach(proc, lang, name, row, var):
        """Attach, stop at a breakpoint, look at a variable, disconnect: the program must go on."""
        a.breakpoints.clear()
        a.open_file(d.path(name))
        a.attach_dialog()
        pump(a, lambda: a.popups, 30)
        item = next((i for i in a.popups[-1].items if i.value and i.value['pid'] == proc.pid), None) if a.popups else None
        a.popups.clear()
        check('%s: the program is listed' % lang, item and item.value['lang'] == lang, (item and item.value))
        if not item:
            return
        a.attach_to(item.value)
        check('%s: attached' % lang, pump(a, lambda: a.status_text.startswith(('Attached', 'Cannot')), 60) and a.status_text.startswith('Attached'), (a.status_text, text()))
        a.toggle_breakpoint(row)                            # while it runs
        ok = pump(a, lambda: a.debug.suspended, 30)
        check('%s: a breakpoint' % lang, ok and a.debug.location == (d.path(name), row) and var in {v.name for v in a.debug.vars}, (a.debug.state, a.debug.location, [v.name for v in a.debug.vars]))
        a.debug.step('over')
        check('%s: a step' % lang, pump(a, lambda: a.debug.suspended, 20) and a.debug.location[1] != row, a.debug.location)
        a.action_stop()
        check('%s: disconnected' % lang, pump(a, lambda: not a.debug.active, 20), a.debug.state)
        size = os.path.getsize(d.path('log'))
        check('%s: the program goes on' % lang, pump(a, lambda: proc.poll() is None and os.path.getsize(d.path('log')) > size, 20), proc.poll())
    cases = [('java', 'src/Serve.java', 'public class Serve {\n    public static void main(String[] a) throws Exception {\n        int n = 0;\n        while (n < 5000) {\n            n++;\n            System.out.println(n);\n            Thread.sleep(20);\n        }\n    }\n}\n', 5, 'n',
              lambda p: [java_bin(), '-agentlib:jdwp=transport=dt_socket,server=y,suspend=n,quiet=y,address=127.0.0.1:%d' % port, '-cp', d.path('cls'), 'Serve'])]
    import socket
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    if languages.node_exe():
        cases.append(('javascript', 'serve.js', 'let n = 0;\nsetInterval(() => {\n  n++;\n  console.log(n);\n}, 20);\n', 3, 'n', lambda p: [languages.node_exe(), p]))
    try:
        with open('/proc/sys/kernel/yama/ptrace_scope') as f:
            allowed = f.read().strip() == '0'
    except OSError:
        allowed = False
    if sys.platform == 'linux' and shutil.which('gdb') and allowed:
        cases.append(('python', 'serve.py', 'import time\n\ndef loop():\n    n = 0\n    while True:\n        n += 1\n        print(n, flush=True)\n        time.sleep(0.02)\n\nloop()\n', 6, 'n', lambda p: [sys.executable, p]))
        cases.append(('python', 'busy.py', 'def loop():\n    n = 0\n    while True:\n        n += 1\n        if n % 20000 == 0:\n            print(n, flush=True)\n\nloop()\n', 3, 'n', lambda p: [sys.executable, p]))
        if shutil.which('cc'):
            cases.append(('cpp', 'serve.c', '#include <stdio.h>\n#include <unistd.h>\nint main(void) {\n    int n = 0;\n    while (1) {\n        n++;\n        printf("%d\\n", n);\n        fflush(stdout);\n        usleep(20000);\n    }\n}\n', 6, 'n', lambda p: [d.path('serve')]))
    else:
        print('  skip  attaching to Python and C: no gdb, or the system does not allow it')
    for lang, name, source, row, var, cmd in cases:
        p = d.write(name, source.encode())
        if lang == 'java':
            from tidea.javatools import javac_cmd
            subprocess.run(javac_cmd() + ['-g', '-d', d.path('cls'), p], check=True)
        if lang == 'cpp':
            subprocess.run(['cc', '-g', '-o', d.path('serve'), p], check=True)
        with open(d.path('log'), 'wb') as log:
            proc = subprocess.Popen(cmd(p), stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        try:
            pump(a, lambda: os.path.getsize(d.path('log')), 20)
            attach(proc, lang, name, row, var)
        finally:
            proc.kill()
            proc.wait()
    if shutil.which('gdb') and shutil.which('cc') and sys.platform == 'linux':
        p = d.write('w.c', b'int main(void) {\n    volatile long n = 0;\n    while (1) {\n        n++;\n    }\n}\n')
        a.breakpoints.clear()
        a.open_file(p)
        a.action_debug()
        pump(a, lambda: a.debug and a.debug.active and getattr(a.debug.backend, 'proc', None), 30)
        pump(a, lambda: False, 1.5)
        a.debug_command('pause')
        check('C: Pause while it runs', pump(a, lambda: a.debug.suspended, 10) and a.debug.reason == 'pause', (a.debug.state, a.debug.reason))
        a.debug.resume()
        pump(a, lambda: False, 0.5)
        a.toggle_breakpoint(3)
        check('C: a new breakpoint while it runs', pump(a, lambda: a.debug.suspended, 10) and a.debug.location == (p, 3), a.debug.location)
        a.debug.stop()
        pump(a, lambda: not a.debug.active, 10)
    if languages.node_exe():
        d.write('log', b'')
        with open(d.path('log'), 'wb') as log:
            proc = subprocess.Popen([languages.node_exe(), d.path('serve.js')], stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        a.breakpoints.clear()
        pump(a, lambda: os.path.getsize(d.path('log')), 20)
        a.attach_to({'lang': 'javascript', 'pid': proc.pid, 'port': 0})
        a.debug.stop()                      # before it is connected
        pump(a, lambda: False, 3)
        size = os.path.getsize(d.path('log'))
        check('stopped while connecting: the program goes on', not a.debug.active and pump(a, lambda: os.path.getsize(d.path('log')) > size, 10), a.debug.state)
        proc.kill()
        proc.wait()
    found = livedebug.program_kind(1, '/usr/bin/java', ['java', '-agentlib:jdwp=transport=dt_socket,server=y,address=*:5005', 'M'], [])
    check('the port of a Java program', found['port'] == 5005 and livedebug.program_kind(1, '/usr/bin/bash', ['bash'], ['/home/me']) is None, found)
    a.stop_services()


def sql_tests():
    import sqlite3
    from tidea import sqlhelp
    d = Dir()
    con = sqlite3.connect(d.path('shop.db'))
    con.executescript('CREATE TABLE users (id INTEGER, email TEXT, "First Name" TEXT); CREATE TABLE orders (id INTEGER, user_id INTEGER, total REAL);')
    con.close()
    d.write('.tidea/databases.json', b'[{"name": "db", "kind": "sqlite", "path": "shop.db"}]')
    d.write('q.sql', b'\n')
    a = make_app(d.root, ['q.sql'])

    def complete(text, key=None):
        """The text with | as the caret -> labels of the suggestions after typing its last character."""
        before, after = text.split('|')
        a.completion = None
        a.buf.lines = (before[:-1] + after).split('\n')
        a.buf.touch()
        head = before[:-1].split('\n')
        a.buf.row, a.buf.col = len(head) - 1, len(head[-1])
        keys(a, before[-1])
        pump(a, lambda: a.completion, 2)
        if key and a.completion:
            keys(a, key)
            return a.buf.text()
        return [i.label for i in a.completion.items] if a.completion else []
    first = complete('SELECT * FROM u|')
    check('SQL: tables after FROM', first and first[0] == 'users' and 'orders' not in first[:1] and 'UNION' not in first, first)
    cases = {'columns of the table used later': ('SELECT em| FROM users', 'email'), 'columns of an alias': ('SELECT o.t| FROM users u JOIN orders o', 'total'),
             'keywords': ('SEL|', 'SELECT'), 'small letters': ('sel|', 'select'), 'all columns after a dot': ('SELECT u.| FROM users u', 'id')}
    for name, (text, want) in cases.items():
        got = complete(text)
        check('SQL: ' + name, got and got[0] == want, got)
    check('SQL: no columns of other tables', 'total' not in complete('SELECT t| FROM users'))
    check('SQL: names with spaces are quoted', complete('SELECT Fi| FROM users', 'Enter').startswith('SELECT "First Name" FROM'), a.buf.text())
    check('SQL: nothing in comments', not complete('-- fro|'))
    a.db_query('CREATE TABLE zebra (stripes INTEGER)')
    pump(a, lambda: 'zebra' in str(a.lists['Database']), 10)
    pump(a, lambda: False, 0.3)
    check('SQL: a new table is known', complete('SELECT * FROM ze|') == ['zebra'], a.lists['Database'])
    check('SQL: names for PostgreSQL and MySQL', (sqlhelp.quoted('Tbl', 'postgres'), sqlhelp.quoted('Tbl', 'mysql'), sqlhelp.quoted('order', 'mysql')) == ('"Tbl"', 'Tbl', '`order`'))
    os.remove(d.path('.tidea/databases.json'))
    b = make_app(d.root, ['q.sql'])
    a = b
    check('SQL: keywords without a database', complete('WHE|') [:2] == ['WHEN', 'WHERE'], complete('WHE|'))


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
        a.git_bisect()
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
    a.bisect_reset(a.git)
    a.buf.lines[0] = 'mine'
    a.buf.touch()
    a.git_bisect()
    check('bisect: changes are not lost', not a.popups and 'stash' in a.status_text, a.status_text)
    git('checkout', '-q', 'a.txt')
    a.check_external_changes()
    a.git_worktrees()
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
    a.remove_worktree(a.git, new)
    check('worktree: files that are not committed are not deleted silently', a.popups and os.path.exists(new))
    press(a, 'Delete')
    check('worktree: removed', not os.path.exists(new) and 'feature/x' in git('branch'))
    a.new_worktree(a.git)
    a.popups[-1].fields[0].edit.text = 'feature/x'
    keys(a, 'Enter')
    press(a, 'Open')
    check('worktree: a known branch opens as a project', a.project.root == new and a.git.branch() == 'feature/x', a.project.root)
    a.popups.clear()


def notebook_tests():
    from tidea import notebook
    from tidea.notebook import NotebookBuffer
    code = ['import math\n', '# %magic in a comment\n', '# \\%odd\n', '%matplotlib inline\n', '!echo hi\n', 'x = (5\n', '  % 3)\n', '# %%\n', '# %% [markdown]\n', '\n', 'x']
    nb = {'cells': [{'cell_type': 'markdown', 'id': 'a1', 'metadata': {}, 'source': ['# Title\n', '\n', ' indented *text*\n', '# %%']},
                    {'cell_type': 'code', 'execution_count': 3, 'id': 'b2', 'metadata': {'tags': ['t']}, 'outputs': [{'data': {'text/plain': ['2']}, 'execution_count': 3, 'metadata': {}, 'output_type': 'execute_result'}], 'source': code},
                    {'cell_type': 'code', 'execution_count': None, 'id': 'c3', 'metadata': {}, 'outputs': [], 'source': []},
                    {'cell_type': 'raw', 'id': 'd4', 'metadata': {}, 'source': ['я 😀\n', '']}],
          'metadata': {'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'}}, 'nbformat': 4, 'nbformat_minor': 5}
    raw = (json.dumps(nb, indent=1, ensure_ascii=False) + '\n').encode()
    nb['cells'][3]['source'] = ['я 😀\n']
    raw = (json.dumps(nb, indent=1, ensure_ascii=False) + '\n').encode()
    d = Dir()
    d.write('n.ipynb', raw)
    b = Buffer.load(d.path('n.ipynb'))
    before = list(b.lines)
    b.tidy()
    check('notebook: nothing to tidy in a file of Jupyter', b.lines == before, b.lines)
    b.touch()
    b.save()
    check('notebook: unchanged bytes', isinstance(b, NotebookBuffer) and d.read('n.ipynb') == raw, (b.text(), d.read('n.ipynb').decode()))
    rnd = random.Random(4)
    bad = None
    pieces = ['# %%', '# %% [markdown]', '#', '# ', '%time x', '%%time', '!ls', '# !ls', '# \\!ls', '# \\\\%%', '  % b', '', ' ', 'x = 1', '\t%cd', '# \\%% [raw]', '%% x', '# %%x']
    for _ in range(3000):
        kind = rnd.choice(['code', 'markdown', 'raw'])
        source = '\n'.join(rnd.choice(pieces) for _ in range(rnd.randrange(0, 6)))
        got = notebook.parse_cells(notebook.notebook_text({'cells': [{'cell_type': kind, 'source': source}, {'cell_type': 'code', 'source': 'z'}]}).split('\n'))
        if [x[:2] for x in got] != [(kind, source), ('code', 'z')]:
            bad = (kind, source, got)
    check('notebook: any text survives', bad is None, bad)
    d.write('julia.ipynb', raw.replace(b'"language": "python"', b'"language": "julia"'))
    d.write('broken.ipynb', b'{"cells": [')
    check('notebook: others are shown as they are', not any(isinstance(Buffer.load(d.path(n)), NotebookBuffer) for n in ('julia.ipynb', 'broken.ipynb')))
    d.write('new.ipynb', b'')
    a = make_app(d.root, ['new.ipynb'])

    def cell(text):
        row = a.buf.cells()[a.buf.cell_at(a.buf.row)][1] + 1
        a.buf.move_to(row, 0)
        a.buf.insert(text)

    def run(which='one'):
        a.run_cells(which)
        return pump(a, lambda: not a.kernels or not next(iter(a.kernels.values())).busy, 30)

    def out(i):
        return [line for o in a.buf.cells()[i][0]['outputs'] for line in notebook.output_text(o)]
    cell('import time\nx = 20\nprint("hello я")\nx + 1')
    run()
    check('notebook: output and the last value', out(0) == ['hello я', '21'], out(0))
    check('notebook: results are beside the cell', 'hello я' in screen_text(a) and '[1] import time' in screen_text(a), screen_text(a))
    keys(a, 'S-Enter')
    pump(a, lambda: not next(iter(a.kernels.values())).busy, 20)
    check('notebook: the next cell is new', len(a.buf.cells()) == 2 and a.buf.cell_at(a.buf.row) == 1, a.buf.text())
    cell('x * 2')
    run()
    check('notebook: variables stay', out(1) == ['40'], out(1))
    a.new_cell()
    cell('def f():\n    return 1 / 0\nf()')
    run()
    check('notebook: an error', 'ZeroDivisionError: division by zero' in out(2) and any('<cell' in x and 'in f' in x for x in out(2)) and 'nbkernel' not in str(out(2)), out(2))
    a.new_cell()
    cell('!echo from the shell\nname = input("who? ")\nname.upper()')
    a.run_cells('one')
    check('notebook: input() asks', pump(a, lambda: a.popups, 20) and 'who?' in str([f.label for f in a.popups[-1].fields]))
    typed(a, 'ann')
    keys(a, 'Enter')
    pump(a, lambda: not next(iter(a.kernels.values())).busy, 20)
    check('notebook: shell commands', out(3) == ['from the shell', 'who? ann', "'ANN'"], out(3))
    if os.name != 'nt':
        a.new_cell()
        cell('while True:\n    time.sleep(0.05)')
        a.run_cells('one')
        pump(a, lambda: False, 0.5)
        a.action_stop()
        check('notebook: Stop interrupts the cell', pump(a, lambda: a.kernels and not next(iter(a.kernels.values())).busy, 10) and 'KeyboardInterrupt' in str(out(4)), out(4))
        a.buf.move_to(a.buf.cells()[1][1] + 1, 0)
        run()
        check('notebook: the variables are still there', out(1) == ['40'], out(1))
    check('notebook: results are unsaved changes', a.buf.modified)
    a.save_buffer(a.buf)
    saved = json.loads(d.read('new.ipynb'))
    check('notebook: saved as Jupyter does', saved['cells'][0]['outputs'][0] == {'name': 'stdout', 'output_type': 'stream', 'text': ['hello я\n']} and
          saved['cells'][0]['outputs'][1]['data']['text/plain'] == ['21'] and saved['cells'][3]['source'][0] == '!echo from the shell\n' and all(c['id'] for c in saved['cells']), saved['cells'][0])
    d.write('closed.ipynb', json.dumps({'cells': [{'cell_type': 'code', 'metadata': {}, 'outputs': [], 'execution_count': None, 'source': ['a = 1\n', 'needle = "x"']}], 'metadata': {}, 'nbformat': 4, 'nbformat_minor': 4}).encode())
    notebook.rewrite(d.path('closed.ipynb'), notebook.file_text(d.path('closed.ipynb')).replace('needle', 'pin'))
    check('notebook: replacing in a closed one', json.loads(d.read('closed.ipynb'))['cells'][0]['source'] == ['a = 1\n', 'pin = "x"'] and a._file_lines(d.path('closed.ipynb'))[2] == 'pin = "x"')
    a.buf.change_id = -1
    a.write_recovery([a.buf])
    a.buf.saved_id = a.buf.change_id
    a.popups.clear()
    a.check_recovery()
    check('notebook: a saved one is not offered for recovery', not a.popups, (a.buf.text(), notebook.file_text(a.buf.path)))
    first = a.buf.cells()[0][0]
    a.buf.move_to(1, 0)
    a.buf.insert('# edited\n')
    check('notebook: an edited cell keeps its result', a.buf.cells()[0][0] is first and out(0)[-1] == '21')
    a.buf.snapshot('edit')
    a.buf.set_text('# %%\n\n')
    a.buf.cells()
    a.buf.undo()
    check('notebook: undo brings the results back', out(0)[-1:] == ['21'], out(0))
    a.restart_notebook()
    a.buf.move_to(a.buf.cells()[1][1] + 1, 0)
    run()
    check('notebook: a new Python has no variables', 'NameError' in str(out(1)), out(1))
    k = next(iter(a.kernels.values()))
    a.stop_services()
    check('notebook: Python ends with the project', pump(a, lambda: k.proc.poll() is not None, 10))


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


# ================================================================ search everywhere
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


# ================================================================ assembly in the editor
def assembly_editor_tests():
    from tidea import asm
    d = Dir()
    d.write('a.asm', b'')
    d.write('b.s', b'main: ret\n')
    a = make_app(d.root, ['a.asm'])
    b = a.buf
    check('assembly files', [f.name for f in (b, a.open_file(d.path('b.s')))] == ['a.asm', 'b.s'] and b.lang == a.buf.lang == 'asm')
    a.open_file(b.path)
    typed(a, 'main:')
    keys(a, 'Enter')
    typed(a, "mov eax, 5 ; don't")
    keys(a, 'Enter')
    typed(a, 'ret')
    check('indentation after a label, apostrophes in comments', b.lines == ['main:', "    mov eax, 5 ; don't", '    ret'], b.lines)
    b.move_to(1, 0)
    keys(a, 'C-/')
    once = b.lines[1]
    b.move_to(1, 0)
    keys(a, 'C-/')
    check('comments', (once, b.lines[1]) == (";    mov eax, 5 ; don't", "    mov eax, 5 ; don't"), (once, b.lines[1]))
    b.set_text('section .text\nmain:mov   eax,5;c\n\tret')
    a.reformat_code()
    check('formatting', b.lines == ['section .text', 'main: mov eax, 5  ;c', '    ret'], b.lines)
    keys(a, 'C-z')
    check('undoing it', b.lines[1] == 'main:mov   eax,5;c')
    b.set_text('section .text\nmain:\n    mov eax, 5\n    inc eax\n    dec eax\n    ret')
    b.anchor, b.row, b.col = (3, 0), 4, 4
    keys(a, 'C-M-m')
    if asm.ARM:
        a.popups.clear()
    else:
        keys(a, 'C-u')
        typed(a, 'main')
        keys(a, 'Enter')
        check('extract procedure: a used name is refused', a.popups and 'used' in a.popups[-1].error)
        keys(a, 'C-u')
        typed(a, 'work')
        keys(a, 'Enter')
        check('extract procedure', b.lines == ['section .text', 'main:', '    mov eax, 5', '    call work', '    ret', '', 'work:', '    inc eax', '    dec eax', '    ret'], b.lines)
        keys(a, 'C-z')
        check('one step to undo', b.lines[3] == '    inc eax')
    b.set_text(asm.hello()[1] if not asm.ARM else 'global main\nhello: db 1\nsection .text\nmain:\n.next:\n    jmp .next\n')
    a.file_structure()
    labels = [i.label for i in a.popups.pop().items]
    check('structure: labels and data', 'hello' in labels and any(x.endswith('main') for x in labels) and '    .next' in labels, labels)
    a.search_everywhere('Symbols')
    typed(a, 'main')
    check('symbols', any('main' in i.label and i.right == 'a.asm' for i in a.popups.pop().view))
    shown = screen_text(a)
    check('a run mark next to main', any('▶' in line and 'main:' in line for line in shown.split('\n')))
    row = next(i for i, line in enumerate(b.lines) if 'jmp .next' in line or 'jle .next' in line)
    b.move_to(row, b.lines[row].index('next') + 1)
    a._rename_in_buffer(b, 'next', 'again')
    check('renaming a local label', '.again:' in b.text() and 'next' not in b.text(), b.text())
    for fn in (a.reformat_code, a.change_signature_action, a.extract_variable_action, a.inline_action, a.surround_with, a.generate, a.quick_fix):
        before = b.text()
        fn()
        a.popups.clear()
        check('%s leaves assembly alone' % fn.__name__, b.text() == before)
    for text, gas, want in (('mov rax, 0ffh ; c', False, ['keyword', 'builtin', 'op', 'number', 'comment']),
                            ("x: db 'C:\\', 0", False, ['method_decl', 'op', 'annotation', 'string', 'op', 'number']),
                            ('movq $5, %rax # c', True, ['keyword', 'op', 'number', 'op', 'builtin', 'comment']),
                            ('.section .text', True, ['annotation', 'op', 'ident'])):
        got = [k for _, _, k in asm.tokenize(text, 0, gas)[0]]
        check('assembly colors: %s' % text, got == want, got)
    rnd, bad = random.Random(2), None
    for _ in range(20000):
        line = ''.join(rnd.choice(['mov ', 'rax', '%', '$', '.', ':', ';', '#', '"', "'", '`', '\\', '/*', '*/', '//', '5', 'h', ' ', 'я', ',', 'b.eq', 'db ']) for _ in range(rnd.randrange(12)))
        for gas in (False, True):
            toks, _ = asm.tokenize(line, rnd.choice([0, 0, 1]), gas)
            ends = [0] + [x for t in toks for x in t[:2]]
            if ends != sorted(ends) or ends[-1] > len(line):
                bad = (line, toks)
    check('assembly tokens are ordered', bad is None, bad)
    out = asm.parse_output("a.asm:5: error: parser: instruction expected\na.asm:6: warning: label alone [-w+label-orphan]\n"
                           "/usr/bin/ld: /p/m.s:3:(.text+0x1): undefined reference to `foo'\nC:\\x\\a.asm:7: error: bad\nmain.S:3:10: fatal error: x.h: No such file\n", '/p')
    check('assembler messages', [(os.path.basename(p.replace('\\', '/')), r, s) for p, r, c, s, m in out] ==
          [('a.asm', 4, 'ERROR'), ('a.asm', 5, 'WARNING'), ('m.s', 2, 'ERROR'), ('a.asm', 6, 'ERROR'), ('main.S', 2, 'ERROR')], out)


# ================================================================ debugger connections
def connection_tests():
    import queue
    from tidea.debugger import PythonBackend
    from tidea.debugx import DapBackend

    class Reset:
        def readline(self):
            raise ConnectionResetError(10054, 'reset by the stopped program')

    for cls, field in ((PythonBackend, 'error'), (DapBackend, 'message')):
        backend = cls.__new__(cls)
        answer = queue.Queue()
        backend.pending = {1: answer}
        backend.program = type('Program', (), {'finished': lambda self, code: None})()
        (backend._read if cls is PythonBackend else backend._reader)(Reset())
        check('%s: a reset connection ends the waiting' % cls.__name__, field in answer.get(timeout=1))


# ================================================================ compilers
def toolchain_tests():
    from tidea import javatools, toolchains
    d = Dir()
    cls = 'public class %s { public static void main(String[] a) { System.out.println("Привет".length() + "Привет"); } }\r\n'
    files = [d.write('Ru.java', (cls % 'Ru').encode('cp1251')), d.write('Bom.java', textfile.BOM + (cls % 'Bom').encode())]
    plain = d.write('Plain.java', (cls % 'Plain').encode())
    check('only unusual sources are copied for the compiler', javatools.utf8_copy(plain) == '' and all(javatools.utf8_copy(f) for f in files))
    check('encoding for a compiler', (textfile.common_encoding(files[:1]), textfile.common_encoding([plain]), textfile.common_encoding([files[0], plain])) ==
          ('windows-1251', 'utf-8', 'utf-8'))
    if javatools.java_bin():
        h = javatools.Helper()
        out = d.path('out')
        args = []
        for f in files + [plain]:
            args += [f, javatools.utf8_copy(f)]
        rows = h.request('BUILD', '', out, '', *args)
        h.close()
        runs = [subprocess.run([javatools.java_bin(), '-Dstdout.encoding=UTF-8', '-Dfile.encoding=UTF-8', '-cp', out, c], capture_output=True).stdout.strip()
                for c in ('Ru', 'Bom', 'Plain')]
        check('Java builds windows-1251 sources and a BOM', runs == ['6Привет'.encode()] * 3, (rows, runs))

    check('language list', toolchains.parse('C++, ts,kotlin,js') == ['java', 'cpp', 'javascript', 'kotlin'] and toolchains.parse(' ') == [], toolchains.parse('C++, ts,kotlin,js'))
    try:
        toolchains.parse('java,cobol')
        check('unknown language', False)
    except ValueError as e:
        check('unknown language', str(e) == 'cobol')
    calls = []
    saved = toolchains.winget, toolchains.installed, toolchains.install_kotlin, toolchains.system_install
    ready = {'python'}
    toolchains.winget = toolchains.system_install = lambda what, extra=None: calls.append(what) or what not in ('GoLang.Go', 'go')
    toolchains.installed = lambda key: key in ready or (key == 'cpp' and len(calls) == 2)

    def broken():
        raise OSError('checksum mismatch')
    toolchains.install_kotlin = broken
    try:
        n = toolchains.install(['python', 'go', 'kotlin', 'cpp'])
        check('installing languages: skips what is there, goes on after an error', n == 2 and len(calls) == 2, (n, calls))
        check('installing languages: tools the IDE does not find are an error', toolchains.install(['asm']) == 1)
    finally:
        toolchains.winget, toolchains.installed, toolchains.install_kotlin, toolchains.system_install = saved
    setup = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'packaging', 'windows', 'tidea.iss'), encoding='utf-8-sig').read()
    import re
    check('the setup program offers the same languages', set(re.findall(r"AddLanguage\(\d, '(\w+)'", setup)) == set(toolchains.LANGUAGES))


# ================================================================ AI assistants
FAKE_OPENCODE = r"""#!%s
import json, os, sys, time
args, here = sys.argv[1:], os.getcwd()
def out(kind, **data):
    print(json.dumps({'type': kind, 'timestamp': int(time.time() * 1000), 'sessionID': 'ses_1', **data}), flush=True)
def tool(name, inp, **state):
    out('tool_use', part={'tool': name, 'state': {'status': 'completed', 'input': inp, **state}})
def put(name, text):
    os.makedirs(os.path.dirname(os.path.join(here, name)), exist_ok=True)
    open(os.path.join(here, name), 'w').write(text)
if args[:2] == ['session', 'list']:
    print(json.dumps([{'id': 'ses_9', 'title': 'Old talk', 'updated': 1000, 'directory': here},
                      {'id': 'ses_8', 'title': 'Elsewhere', 'updated': 1000, 'directory': '/'}]))
    sys.exit()
if args[:2] == ['session', 'export']:
    print(json.dumps({'messages': [{'type': 'user', 'text': 'hi\n\n<ide_instructions>x'}, {'type': 'idle'},
                                   {'type': 'assistant', 'content': [{'type': 'text', 'text': 'hello'}, {'type': 'tool'}]}]}))
    sys.exit()
prompt = sys.stdin.read()
json.dump({'args': args, 'prompt': prompt, 'config': os.environ.get('OPENCODE_CONFIG_CONTENT', '')}, open(os.environ['FAKE_LOG'], 'w'))
if prompt.startswith('old version'):
    sys.exit('Unknown argument: standalone')
if prompt.startswith('wait'):
    out('text', part={'text': 'thinking'})
    time.sleep(60)
if prompt.startswith('broken'):
    out('error', error={'type': 'unknown', 'message': 'No model'})
    sys.exit(1)
out('step_start', part={})
if prompt.startswith('edit'):
    out('text', part={'text': 'Let me look.'})
    put('a.txt', 'changed\n')
    tool('edit', {'path': 'a.txt', 'oldString': 'x', 'newString': 'y'})
    put('new/b.txt', 'b\n')
    tool('write', {'path': os.path.join(here, 'new', 'b.txt'), 'content': 'b'})
    if os.path.exists('gone.txt'):
        os.remove('gone.txt')
    put('out/c.txt', 'generated\n')
    tool('patch', {'patchText': '*** Begin Patch\n*** Delete File: gone.txt\n*** Update File: out/c.txt\n*** End Patch'})
    out('tool_use', part={'tool': 'shell', 'state': {'status': 'error', 'input': {'command': 'rm -rf /'}, 'error': 'Permission denied: shell'}})
    out('step_finish', part={'cost': 0.5})
    out('step_start', part={})
out('text', part={'text': 'Done.'})
"""

FAKE_CLAUDE = r"""#!%s
import json, os, sys
prompt = sys.stdin.read()
def out(**ev):
    print(json.dumps(ev), flush=True)
json.dump({'args': sys.argv[1:], 'prompt': prompt, 'key': os.environ.get('ANTHROPIC_API_KEY')}, open(os.environ['FAKE_LOG'], 'w'))
out(type='system', subtype='init', session_id='c1')
out(type='assistant', message={'content': [{'type': 'text', 'text': 'Hello'}]})
out(type='result', session_id='c1', total_cost_usd=0.1, result='Hello', permission_denials=[{'tool_name': 'Bash', 'tool_input': {'command': 'rm x'}}])
"""


def assistant_tests():
    from tidea import opencode, updater
    from tidea.assistant import ai_text
    old_settings, old_path = dict(updater.settings()), os.environ['PATH']

    def choose(value):
        updater.save_settings({**updater.settings(), 'assistant': value})
    d = Dir()
    d.write('a.txt', 'Привет\r\n'.encode('cp1251'))
    d.write('gone.txt', b'old\n')
    d.write('out/c.txt', b'built\n')
    a = make_app(d.root, ['a.txt'])
    a.bottom_tab = 'Run'
    a.resync_terminal = lambda: None
    labels = lambda: [it[0] for _, items in a.menus() for it in items if it]
    check('Claude alone is the default', a.ai_tabs() == ('Claude',) and 'Ask Claude…' in labels() and 'OpenCode' not in labels(), a.ai_tabs())
    a.settings_dialog()
    dialog = a.popups.pop()
    field = next(f for f in dialog.fields if f.label.startswith('AI assistant'))
    next(f for f in dialog.fields if f.label.startswith('Interface language')).choice = 1
    for i, (value, tabs) in enumerate((('claude', ['Claude']), ('opencode', ['OpenCode']), ('both', ['Claude', 'OpenCode']))):
        field.choice = i
        err = dialog.on_ok([f.value for f in dialog.fields])
        a.popups.clear()
        check('settings: %s' % value, not err and updater.settings()['assistant'] == value and
              [t for t in a.visible_bottom_tabs() if t in ('Claude', 'OpenCode')] == tabs, (err, a.visible_bottom_tabs()))
        if value == 'opencode':
            check('menus name the chosen assistant', 'Ask OpenCode…' in labels() and not any('Claude' in x for x in labels()), labels())
    a.show_bottom('OpenCode', focus=True)
    a.show_bottom('Run')
    check('the last used assistant answers', a.ai_name() == 'OpenCode')
    a.show_bottom('OpenCode')
    choose('claude')
    a.ai_tab_check()
    check('the window of a switched off assistant is not left open', a.bottom_tab == 'Claude' and 'Claude' in screen_text(a))
    check('names of tool windows stay', ai_text('Claude', 'OpenCode') == 'Claude' and ai_text('Claude Code (full screen)', 'OpenCode') == 'OpenCode (full screen)')

    rules = lambda mode: {(r['action'], r['resource']): r['effect'] for r in opencode.mode_config(mode)['agents']['build']['permissions']}
    check('Ask cannot edit or run commands', rules('ask')[('edit', '*')] == rules('ask')[('shell', '*')] == 'deny' and 'allow' not in rules('ask').values())
    check('Code runs only development commands', ('edit', '*') not in rules('code') and rules('code')[('shell', '*')] == 'deny' and
          rules('code')[('shell', 'javac *')] == 'allow' and ('shell', 'rm *') not in rules('code'))
    check('Full has no limits', opencode.mode_config('full') == {})

    if os.name != 'nt':
        exe = d.path('../fake-bin/opencode')
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        with open(exe, 'w') as f:
            f.write(FAKE_OPENCODE.replace('%s', sys.executable, 1))
        os.chmod(exe, 0o755)
        os.environ['PATH'] = os.path.dirname(exe) + os.pathsep + old_path
        os.environ['FAKE_LOG'] = log = os.path.join(HOME, 'opencode.json')
        choose('both')
        a.show_bottom('OpenCode', focus=True)
        ch = a.claude_chat()

        def until(test, seconds=15):
            end = time.time() + seconds
            while time.time() < end:
                a.process_queue()
                if test():
                    return True
                time.sleep(0.02)
            return False

        def sent():
            with open(log) as f:
                return json.load(f)

        def ask(text):
            finished = []
            real, a.post = a.post, lambda fn: (finished.append(1) if getattr(fn, '__name__', '') == 'done' else None, real(fn))[1]
            a.claude_send(text)
            ok = until(lambda: finished and not ch.busy)
            a.process_queue()
            a.post = real
            return ok
        try:
            check('OpenCode answers', ask('edit the files'), ch.snapshot())
            texts = [e[1] for e in ch.snapshot() if e[0] == 'assistant']
            check('its answer is shown', texts == ['Let me look.', 'Done.'] and ch.session_id == 'ses_1' and ch.cost == 0.5, ch.snapshot())
            check('a refused command is explained', any('Not allowed in Code mode: shell rm -rf /' in e[1] for e in ch.snapshot()), ch.snapshot())
            check('the prompt has the context, the run its rules', 'ide_context' in sent()['prompt'] and '--standalone' in sent()['args'] and
                  '"javac *"' in sent()['config'] and '--auto' not in sent()['args'], sent()['args'])
            check('changed files are offered for review', a.popups and 'OpenCode changed 3 files' in a.popups[-1].title, [getattr(p, 'title', p) for p in a.popups])
            review, first = a.claude_pending, a.popups[-1]
            check('files in build folders cannot be reverted by mistake', d.path('out/c.txt') not in review[2], review[2])
            d.write('other.txt', b'2\n')
            a.claude_review_offer({d.path('other.txt'): b'1\n'}, 'Claude')      # the other assistant finishes meanwhile
            a.popups = [first]
            press(a, 'Revert All')
            check('Revert All restores exactly these files', d.read('a.txt') == 'Привет\r\n'.encode('cp1251') and d.read('gone.txt') == b'old\n' and
                  not os.path.exists(d.path('new/b.txt')) and d.read('other.txt') == b'2\n' and d.read('out/c.txt') == b'generated\n')
            a.popups.clear()
            ch.mode = 'full'
            ask('hello')
            check('the conversation goes on; Full approves everything', sent()['args'][-3:] == ['--auto', '--session', 'ses_1'] and not sent()['config'], sent())
            ch.mode = 'code'
            ask('old version')
            check('an old OpenCode is explained', any(opencode.UPGRADE_HINT in e[1] for e in ch.snapshot() if e[0] == 'error'), ch.snapshot())
            ask('broken')
            check('errors are shown', ch.snapshot()[-1] == ['error', 'No model'], ch.snapshot()[-1])
            a.claude_send('wait')
            until(lambda: ch.snapshot()[-1][1] == 'thinking')
            check('both can work at the same time', ch.busy and not (a.show_bottom('Claude'), a.claude_chat().busy)[1])
            a.show_bottom('OpenCode')
            ch.stop()
            check('Stop', until(lambda: not ch.busy) and ch.snapshot()[-1] == ['info', 'Stopped.'], ch.snapshot()[-1])
            a.claude_send('wait')
            until(lambda: ch.snapshot()[-1][1] == 'thinking')
            ch.new_chat()
            time.sleep(0.3)
            check('a new chat starts empty', not ch.busy and ch.session_id is None and ch.snapshot() == [], ch.snapshot())
            a.claude_sessions_popup()
            check('conversations of this folder', until(lambda: a.popups) and [i.label for i in a.popups[-1].items] == ['Old talk'])
            p = a.popups.pop()
            p.on_select(p.items[0])
            check('an old conversation is continued', until(lambda: ch.session_id == 'ses_9') and
                  ch.snapshot()[:2] == [['user', 'hi'], ['assistant', 'hello']], ch.snapshot())
            ask('hello')
            check('… in a copy', sent()['args'][-3:] == ['--session', 'ses_9', '--fork'], sent()['args'])
            got = []
            a.ai_oneshot('edit', lambda text, err: got.append((text, err)))
            check('short questions: only the answer, read-only', until(lambda: got) and got == [('Done.', '')] and '"edit"' in sent()['config'], got)
            got.clear()
            a.ai_oneshot('broken', lambda text, err: got.append((text, err)))
            check('short questions: errors', until(lambda: got) and got == [('', 'No model')], got)

            claude = os.path.join(os.path.dirname(exe), 'claude')
            with open(claude, 'w') as f:
                f.write(FAKE_CLAUDE.replace('%s', sys.executable, 1))
            os.chmod(claude, 0o755)
            a.show_bottom('Claude', focus=True)
            ch = a.claude_chat()
            os.environ['ANTHROPIC_API_KEY'] = 'x'
            ask('hi')
            del os.environ['ANTHROPIC_API_KEY']
            check('Claude answers', [e[1] for e in ch.snapshot()][:2] == ['hi', 'Hello'] and 'Not allowed in Code mode: Bash rm x' in ch.snapshot()[2][1] and
                  sent()['key'] is None and 'acceptEdits' in sent()['args'], (ch.snapshot(), sent()))
            ask('again')
            check('Claude continues its conversation', sent()['args'][-2:] == ['--resume', 'c1'], sent()['args'])

            before = opencode.Snapshot(a.project)
            before.scan()
            t = time.time()
            d.write('a.txt', b'typed by the user\n')
            os.utime(d.path('a.txt'), (t - 5, t - 5))
            d.write('other.txt', b'changed by the assistant\n')
            os.utime(d.path('other.txt'), (t + 5, t + 5))
            before.scan(until=t)
            check('edits the user makes meanwhile are kept by Revert', before.before(d.path('a.txt')) == b'typed by the user\n' and
                  before.before(d.path('other.txt')) == b'2\n' and before.before(d.path('x.txt')) is None and
                  before.before('/etc/hosts') is opencode.UNKNOWN)
        finally:
            for c in a.ai_chats.values():
                c.stop()
            os.environ['PATH'] = old_path
    updater.save_settings(old_settings)


# ================================================================ language servers in the interface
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


# ================================================================ clipboard over SSH, terminal
def terminal_tests():
    import base64
    from tidea import terminal
    from tidea.util import Clipboard
    old = {k: os.environ.pop(k, None) for k in ('DISPLAY', 'WAYLAND_DISPLAY', 'TMUX', 'SSH_CONNECTION')}
    try:
        if os.name != 'nt' and sys.platform != 'darwin':
            out = []
            c = Clipboard(out.append)
            c.set('Привет 😀\n')
            check('copying over SSH', out == ['\x1b]52;c;%s\x07' % base64.b64encode('Привет 😀\n'.encode()).decode()] and c.get()[0] == 'Привет 😀\n', out)
            c.set('x' * (1 << 21))
            check('a huge text stays in the IDE', len(out) == 1 and len(c.get()[0]) == 1 << 21)
    finally:
        os.environ.update({k: v for k, v in old.items() if v is not None})
    if os.name == 'nt':
        return

    class App:
        wake = staticmethod(lambda: None)
    t = terminal.TerminalSession(App(), HOME)
    t.start(80, 20)
    try:
        check('the shell has its own process group', os.getpgid(t.proc.pid) != os.getpgrp())      # closing it must not end the IDE

        def shown(text, timeout=15):
            end = time.time() + timeout
            while time.time() < end:
                if any(''.join(c[0] for c in row).startswith(text) for row in t.emu.main):
                    return True
                time.sleep(0.05)
            return False
        t.write('echo ready-$((1+1))\r')
        check('the shell answers', shown('ready-2'))
        t.write('sleep 60\r')
        time.sleep(0.7)
        t.write('\x03')
        t.write('echo after-$((1+1))\r')
        check('Ctrl+C stops a program in the terminal', shown('after-2'))
    finally:
        t.close()
    check('the IDE outlives its terminal', t.proc.wait(timeout=10) is not None)


# ================================================================ containers
FAKE_DOCKER = r"""#!/bin/sh
# runs "in the container" on this computer and keeps a list of the commands
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$1" in
  container) test -e "$FAKE_DOCKER_LOG.made"; exit ;;
  run) touch "$FAKE_DOCKER_LOG.made"; exit ;;
  rm) rm -f "$FAKE_DOCKER_LOG.made"; exit ;;
  compose) case "$*" in
      *version) ;;
      *config*) echo '{"services": {"db": {"image": "x"}, "app": {"ports": [{"target": 80, "published": "80"}]}}}' ;;
      *ps*) cat "$FAKE_DOCKER_LOG.up" 2>/dev/null ;;
      *up*) echo abc123 > "$FAKE_DOCKER_LOG.up" ;;
    esac; exit 0 ;;
  exec) shift ;;
  *) exit 0 ;;
esac
while :; do
  case "$1" in
    -i|-t|-it) shift ;;
    -w) cd "$2" || exit 1; shift 2 ;;
    -u) shift 2 ;;
    -e) export "$2"; shift 2 ;;
    *) break ;;
  esac
done
shift
export IN_CONTAINER=yes
exec setsid -w "$@"
"""


DEBUGGED = (('python', 'dbg.py', 'x = 1\ny = x + 1\nprint("end", y)\n', 2), ('c', 'dbg.c', '#include <stdio.h>\nint main(void) {\n    int y = 2;\n    printf("end %d\\n", y);\n    return 0;\n}\n', 3),
            ('javascript', 'dbg.js', 'const x = 1;\nconst y = x + 1;\nconsole.log("end", y);\n', 2),
            ('java', 'Dbg.java', 'public class Dbg {\n  public static void main(String[] a) {\n    int y = 2;\n    System.out.println("end " + y);\n  }\n}\n', 3))


def debug_in_container(a, d, text, langs=('python', 'c', 'javascript')):
    for lang, name, source, row in DEBUGGED:
        tool = {'c': 'gdb', 'javascript': 'node'}.get(lang)
        if lang not in langs or (tool and not shutil.which(tool) and not a.there_is(tool)):
            continue
        d.write(name, source.encode())
        a.refresh_index(force=True)
        a.open_file(d.path(name))
        a.breakpoints.clear()
        a.toggle_breakpoint(row)
        a.action_debug()
        pump(a, lambda: a.popups or a.debug and a.debug.suspended, 60)
        if a.popups and a.popups[-1].title == 'Debugger':           # gdb is installed on request
            press(a, 'Install It')
        ok = pump(a, lambda: a.debug and a.debug.suspended, 180)
        check('%s is debugged there' % lang, ok and a.debug.location == (d.path(name), row) and
              {v.name: v.value.strip() for v in a.debug.vars}.get('y') == '2', (a.status_text, a.debug and (a.debug.state, a.debug.location, [(v.name, v.value) for v in a.debug.vars]),
                                                                            text()[-900:], a.build_console.snapshot()[-6:] if getattr(a, 'build_console', None) else ''))
        if a.debug:
            a.debug.resume()
            check('%s: it ends there' % lang, pump(a, lambda: a.debug.state == 'terminated' and 'end 2' in text(), 30), (a.debug.state, text()))
    a.breakpoints.clear()


def container_tests():
    from tidea import containers, languages
    from tidea.javatools import java_bin
    check('JSON with comments', containers.parse_jsonc('{ // a\n "u": "http://x/*y*/,}", /* b\n */ "l": [1, 2,], }') == {'u': 'http://x/*y*/,}', 'l': [1, 2]})
    d = Dir()
    d.write('.devcontainer/devcontainer.json', b'{"build": {"dockerfile": "Dockerfile", "context": ".."}, "containerEnv": {"A": "${containerWorkspaceFolder}/x", "B": "${localEnv:HOME}"},'
            b'"forwardPorts": [8080], "postCreateCommand": "echo made > made.txt", /* c */ "remoteUser": "dev",}')
    d.write('.devcontainer/Dockerfile', b'FROM python:3\n')
    p = containers.plan(d.root, {'dev': '.devcontainer/devcontainer.json'})
    cmds = containers.create_commands('docker', 'n', d.root, p)
    check('dev container', cmds[0] == ['docker', 'build', '-t', 'n', '-f', d.path('.devcontainer/Dockerfile'), d.root] and
          'A=%s/x' % d.root in cmds[1] and not any('localEnv' in x for x in cmds[1]) and '127.0.0.1:8080:8080' in cmds[1] and
          cmds[2] == ['docker', 'exec', '-u', 'dev', '-w', d.root, 'n', 'sh', '-c', 'echo made > made.txt'], cmds)
    first = containers.container_name(d.root, p)
    d.write('.devcontainer/Dockerfile', b'FROM python:3.12\n')
    check('a changed Dockerfile is a new container', containers.container_name(d.root, p) != first)
    if sys.platform != 'linux' or not shutil.which('setsid'):
        return
    bins = Dir()
    os.chmod(bins.write('docker', FAKE_DOCKER.encode()), 0o755)
    old = dict(os.environ)
    os.environ.update(PATH=os.pathsep.join([bins.root, os.path.dirname(java_bin()), old['PATH']]), FAKE_DOCKER_LOG=bins.path('log'))
    d = Dir()
    d.write('.devcontainer.json', b'{"image": "python:3", "postCreateCommand": ["sh", "-c", "echo made > made.txt"]}')
    d.write('a.py', b'import os, sys\nprint("in", os.environ.get("IN_CONTAINER"), sys.argv[0])\n')
    d.write('loop.py', b'import time, os\nopen("pid", "w").write(str(os.getpid()))\ntime.sleep(100)\n')
    d.write('m.c', b'#include <stdio.h>\nint main(void) { puts("c-ok"); return 0; }\n')
    d.write('bad.c', b'int main(void) { return y; }\n')
    a = make_app(d.root, ['a.py'])

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        a.container_dialog()
        labels = [i.label for i in a.popups[-1].items]
        check('what to run in', labels == ['This computer', 'Dev container', 'Another image…'], labels)
        keys(a, 'Down', 'Enter')
        check('the container starts', pump(a, lambda: a.container, 20) and d.read('made.txt') == b'made\n' and languages.elsewhere)
        a.action_run()
        check('a program runs in it', pump(a, lambda: a.run_session and not a.run_session.alive, 20) and 'in yes %s' % d.path('a.py') in text(), text())
        a.open_file(d.path('loop.py'))
        a.action_run()
        pump(a, lambda: os.path.exists(d.path('pid')) and d.read('pid'), 20)
        pid = int(d.read('pid'))
        a.action_stop()

        def gone():
            try:
                with open('/proc/%d/stat' % pid) as f:
                    return f.read().rsplit(')', 1)[1].split()[0] == 'Z'        # ended; nobody collects it in a container without init
            except OSError:
                return True
        check('Stop ends it there too', pump(a, gone, 10))
        if shutil.which('cc'):
            a.open_file(d.path('m.c'))
            a.action_run()
            check('C is compiled and runs in it', pump(a, lambda: 'c-ok' in text(), 20) and ' cc -std' in bins.read('log').decode(), text())
            pump(a, lambda: not a.run_session.alive)
            a.open_file(d.path('bad.c'))
            a.action_run()
            check('compiler messages lead to the file', pump(a, lambda: any(v and v[0] == d.path('bad.c') for _, v in a.lists['Build']), 20), a.lists['Build'])
        pump(a, lambda: not a.build_running)
        debug_in_container(a, d, text)
        session = a.container
        a.restart_services()
        check('new settings keep the container', a.container is session and languages.elsewhere)
        debug_in_container(a, d, text, ('java',))
        a.stop_services()
        pump(a, lambda: b'stop -t 1' in bins.read('log'))
        check('it stops with the IDE', a.container is None and not languages.elsewhere and b'stop -t 1' in bins.read('log'))

        # ------------------------------------------------------------ Docker Compose
        d2 = Dir()
        d2.write('.devcontainer/devcontainer.json', b'{"dockerComposeFile": ["../compose.yml"], "service": "app", "forwardPorts": [80, 3000, "db:5432"], "containerEnv": {"P": "a$b"},'
                 b'"postCreateCommand": "echo made >> made.txt"}')
        d2.write('compose.yml', b'services: {}')
        d2.write('a.py', b'import os\nprint("in", os.environ.get("IN_CONTAINER"))\n')
        a = make_app(d2.root, ['a.py'])
        a.container_dialog()
        labels = [(i.label, i.detail) for i in a.popups.pop().items]
        check('Compose: offered', ('Docker Compose', 'compose.yml') in labels, labels)
        for i in range(2):
            a.choose_container({'dev': '.devcontainer/devcontainer.json'})
            check('Compose: the service starts', pump(a, lambda: a.container, 20) and a.container['name'] == 'abc123' and d2.read('made.txt') == b'made\n', a.status_text)
        line = [x for x in bins.read('log').decode().split('\n') if ' up ' in x][-1]
        with open([x for x in line.split() if x.endswith('.json')][0]) as f:
            extra = json.load(f)['services']['app']
        check('Compose: the project is mounted, ports are opened once', extra['volumes'][0]['target'] == d2.root and extra['ports'] == ['127.0.0.1:3000:3000'] and
              extra['environment'] == {'P': 'a$$b'} and 'entrypoint' not in extra and line.endswith('--build'), (extra, line))
        a.action_run()
        check('Compose: a program runs in it', pump(a, lambda: a.run_session and not a.run_session.alive, 20) and 'in yes' in text(), text())
        a.choose_service('docker', {'compose': 'compose.yml'})
        keys(a, 'Down', 'Enter')
        check('Compose: a service without devcontainer.json', pump(a, lambda: a.container and a.container['label'] == 'db', 20), a.status_text)
        a.choose_container({'compose': 'compose.yml', 'service': 'no'})
        check('Compose: an unknown service', a.status_err and 'no service no' in a.status_text, a.status_text)
        a.stop_services()
        check('Compose: everything stops', b'stop -t 1' in bins.read('log').split(b' up ')[-1])

        a = make_app(d.root, ['a.py'])
        check('opening a project starts nothing', a.container is None)
        a.action_run()
        check('running asks first', a.popups and '.devcontainer.json' in a.popups[-1].message)
        press(a, 'Run on This Computer')
        check('this computer', pump(a, lambda: a.run_session and not a.run_session.alive, 20) and 'in None' in text(), text())
        a.container_declined = None
        a.action_run()
        press(a, 'Start It')
        check('a known container starts again and the program follows', pump(a, lambda: 'in yes' in text(), 20) and b'\nstart tidea-' in bins.read('log'), text())
        a.choose_container({})
        check('back to this computer', a.container is None and 'container' not in a.project.config)
        a.project.config['container'] = {'dev': 'none.json'}
        a.start_container()
        check('a missing file is no crash', 'Dev container' in a.status_text, a.status_text)
        a.stop_services()
    finally:
        languages.elsewhere = False
        os.environ.clear()
        os.environ.update(old)


FAKE_PYTEST = b"""import runpy
def main(args):
    path, name = args[-1].split('::')
    runpy.run_path(path)[name]()
"""
FAKE_JUNIT = {
    'org/junit/jupiter/api/Test.java': 'package org.junit.jupiter.api; import java.lang.annotation.*; @Retention(RetentionPolicy.RUNTIME) public @interface Test { }',
    'Launch.java': """public class Launch { public static void main(String[] a) throws Exception {
        String cp = "", sel = "";
        for (int i = 0; i < a.length; i++) { if (a[i].equals("--class-path")) cp = a[i + 1]; if (a[i].equals("--select-method")) sel = a[i + 1]; }
        java.util.List<java.net.URL> urls = new java.util.ArrayList<>();
        for (String p : cp.split(java.io.File.pathSeparator)) urls.add(new java.io.File(p).toURI().toURL());
        Class<?> c = new java.net.URLClassLoader(urls.toArray(new java.net.URL[0])).loadClass(sel.split("#")[0]);
        java.lang.reflect.Method m = c.getDeclaredMethod(sel.split("#")[1]); m.setAccessible(true);
        var k = c.getDeclaredConstructor(); k.setAccessible(true); m.invoke(k.newInstance()); } }""",
}


def junit_debug_test():
    import zipfile
    from tidea.javatools import javac_cmd
    lib, d = Dir(), Dir()
    for name, text in FAKE_JUNIT.items():
        lib.write(name, text.encode())
    r = subprocess.run(javac_cmd() + ['-nowarn', '-d', lib.path('out')] + [lib.path(n) for n in FAKE_JUNIT], capture_output=True, text=True)
    os.makedirs(d.path('lib'))
    with zipfile.ZipFile(d.path('lib/junit-platform-console-standalone.jar'), 'w') as z:
        z.writestr('META-INF/MANIFEST.MF', 'Manifest-Version: 1.0\nMain-Class: Launch\n')
        for base, _, files in os.walk(lib.path('out')):
            for f in files:
                z.write(os.path.join(base, f), os.path.relpath(os.path.join(base, f), lib.path('out')).replace(os.sep, '/'))
    d.write('src/CalcTest.java', b'import org.junit.jupiter.api.Test;\npublic class CalcTest {\n    @Test\n    void one() { System.out.println("ONE"); }\n    @Test\n    void two() {\n'
            b'        int y = 2;\n        System.out.println("y=" + y);\n    }\n}\n')
    a = make_app(d.root, ['src/CalcTest.java'], services=True)
    a.refresh_index(force=True)
    a.toggle_breakpoint(7)
    a.buf.move_to(7, 0)
    a.action_debug()
    ok = pump(a, lambda: a.debug and a.debug.suspended, 90)
    check('java: one test stops at its breakpoint', ok and a.debug.location == (d.path('src/CalcTest.java'), 7) and {v.name: v.value for v in a.debug.vars}.get('y') == '2',
          (r.stderr[-300:], a.status_text, a.run_console.snapshot()[-8:], a.build_console.snapshot()[-8:]))
    if a.debug:
        a.debug.resume()
        pump(a, lambda: a.debug.state == 'terminated', 30)
    a.stop_services()


POM = """<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion><groupId>t</groupId><artifactId>t</artifactId><version>1</version>
<properties><maven.compiler.release>17</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies><dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>5.10.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin></plugins></build></project>
"""
GRADLE = """plugins { id 'java' }
repositories { mavenCentral() }
dependencies { testImplementation 'org.junit.jupiter:junit-jupiter:5.10.2'
    testRuntimeOnly 'org.junit.platform:junit-platform-launcher' }
test { useJUnitPlatform() }
"""


def build_tool_debug_tests():
    for tool, name, text in (('mvn', 'pom.xml', POM), ('gradle', 'build.gradle', GRADLE)):
        if not os.environ.get('CI') or not shutil.which(tool) or sys.platform != 'linux':        # they download JUnit
            print('  skip  debugging a test with %s: not installed, or not on a CI machine' % tool)
            continue
        d = Dir()
        d.write(name, text.encode())
        path = 'src/test/java/CalcTest.java'
        d.write(path, b'import org.junit.jupiter.api.Test;\nclass CalcTest {\n    @Test\n    void one() { }\n    @Test\n    void two() {\n        int y = 2;\n'
                b'        System.out.println("y=" + y);\n    }\n}\n')
        a = make_app(d.root, [path], services=True)
        a.toggle_breakpoint(7)
        a.buf.move_to(7, 0)
        for pause in (20, 60, 120, 0):
            a.action_debug()
            ok = pump(a, lambda: a.debug and (a.debug.suspended or a.debug.state == 'terminated'), 300) and a.debug.suspended
            if ok or not re.search('Too Many Requests|status code:? (429|50[0234])|Could not (transfer|GET|HEAD)|timed out', str(a.run_console.snapshot())):
                break
            print('  (Maven Central does not answer; trying again in %d s)' % pause, flush=True)
            time.sleep(pause)
        check('%s: one test stops at its breakpoint' % tool, ok and a.debug.location == (d.path(path), 7) and {v.name: v.value for v in a.debug.vars}.get('y') == '2',
              (a.status_text, a.debug and (a.debug.state, a.debug.location), a.run_console.snapshot()[-15:]))
        if a.debug:
            a.debug.resume()
            check('%s: it ends' % tool, pump(a, lambda: a.debug.state == 'terminated', 90), a.debug.state)
        a.stop_services()


def test_debug_tests():
    junit_debug_test()
    build_tool_debug_tests()
    from tidea import languages, testdebug
    cases = [
        ('python', 'test_a.py', 'def test_one():\n    x = 1\n    assert x == 1\n\ndef test_two():\n    y = 2\n    assert y == 3\n', 6, ('y', '2'), languages.python_exe()),
        ('rust', 'src/lib.rs', 'pub fn f() -> i32 { 2 }\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn one() { assert_eq!(super::f(), 2); }\n    #[test]\n'
         '    fn two() {\n        let y = super::f();\n        assert_eq!(y, 3);\n    }\n}\n', 8, ('y', '2'), languages.cargo() and shutil.which('gdb') and os.name != 'nt'),
        ('go', 'a_test.go', 'package a\n\nimport "testing"\n\nfunc TestOne(t *testing.T) {}\n\nfunc TestTwo(t *testing.T) {\n\ty := 2\n\tif y != 3 {\n\t\tt.Fail()\n\t}\n}\n', 8, ('y', '2'),
         languages.go_exe() and shutil.which('gdb') and os.name != 'nt'),
        ('javascript', 'a.test.js', "const test = require('node:test');\ntest('one', () => {});\ntest('the two', () => {\n  const y = 2;\n  if (y !== 3) throw new Error('no');\n});\n", 4, ('y', '2'),
         languages.node_exe() and languages.node_version(languages.node_exe()) >= (20, 0)),
    ]
    for lang, name, text, row, var, ready in cases:
        if not ready:
            print('  skip  debugging a test: %s is not installed' % lang)
            continue
        d = Dir()
        d.write(name, text.encode())
        real_pytest = lang == 'python' and subprocess.run([languages.python_exe(), '-c', 'import pytest'], capture_output=True).returncode == 0
        if lang == 'python' and not real_pytest:
            d.write('pytest.py', FAKE_PYTEST)
        if lang == 'python':
            print('  (%s pytest)' % ('real' if real_pytest else 'a stand-in for'))
        if lang == 'rust':
            d.write('Cargo.toml', b'[package]\nname = "t"\nversion = "0.1.0"\nedition = "2021"\n')
        if lang == 'go':
            d.write('go.mod', b'module a\n\ngo 1.18\n')
        a = make_app(d.root, [name])
        a.toggle_breakpoint(row)
        a.buf.move_to(row, 0)
        check('%s: the caret is in a test' % lang, testdebug.test_around(a.buf, row) is not None and (lang == 'python' or testdebug.test_around(a.buf, len(a.buf.lines) - 1) is None))
        a.action_debug()
        ok = pump(a, lambda: a.debug and a.debug.suspended, 120)
        check('%s: one test stops at its breakpoint' % lang, ok and a.debug.location == (d.path(name), row),
              (a.status_text, a.debug and a.debug.location, a.run_console.snapshot()[-12:], a.lists['Build'][-5:]))
        check('%s: its variables' % lang, ok and {v.name: v.value.strip() for v in a.debug.vars}.get(var[0]) == var[1], ok and [(v.name, v.value) for v in a.debug.vars])
        if a.debug:
            a.debug.resume()
            if lang == 'python' and not real_pytest and pump(a, lambda: a.debug.suspended, 10):         # the failed assertion; the real pytest catches it
                a.debug.resume()
            check('%s: it ends' % lang, pump(a, lambda: a.debug.state == 'terminated', 40), a.debug.state)
        shown = ''.join(t for line in a.run_console.snapshot() for _, t in line)
        check('%s: the other test does not run' % lang, lang == 'javascript' or not re.search(r'test_?one|\bone\b', shown, re.I), shown)
        a.stop_services()
    d = Dir()
    d.write('a_test.go', b'package a\n\nfunc TestHere(t *testing.T) {\n}\n')
    a = make_app(d.root)
    check('tests of Go are found from the Tests window', a.test_open(('test', 'a', 'TestHere', 'failed', '', '')) and a.buf.row == 2)


def snapshot_tests():
    from tidea import opencode
    d = Dir()
    gone = d.write('gone.txt', b'precious')
    a = make_app(d.root)
    before = opencode.Snapshot(a.project)
    before.scan()
    real = a.project.walk_files

    def walk(*args, **kw):              # the file disappears between listing the folder and reading it
        found = real(*args, **kw)
        os.remove(gone)
        return found
    a.project.walk_files = walk
    before.scan(until=time.time() - 0.5)
    check('a file deleted during the scan can be restored', before.before(gone) == b'precious', before.before(gone))


FAKE_SSH = r"""#!/bin/sh
# the "server" is another folder of this computer; sshfs is replaced by copying before and after
shift 2
tty=no
while :; do case "$1" in -q) shift ;; -tt) tty=yes; shift ;; *) break ;; esac; done
echo "$*" >> "$FAKE_SSH_LOG"
cp -au "$FAKE_MOUNT/." "$FAKE_SERVER/" 2>/dev/null
export IN_SSH=yes HOME="$FAKE_HOME"
[ $tty = yes ] && exec script -qec "$2" /dev/null
setsid -w sh -c "$2"
rc=$?
cp -au "$FAKE_SERVER/." "$FAKE_MOUNT/" 2>/dev/null
exit $rc
"""


def ssh_tests():
    from tidea import languages
    from tidea.javatools import java_bin
    if sys.platform != 'linux' or not shutil.which('setsid') or not shutil.which('cc'):
        return
    bins, server, d = Dir(), Dir(), Dir()
    os.chmod(bins.write('ssh', FAKE_SSH.encode()), 0o755)
    old = dict(os.environ)
    os.environ.update(PATH=os.pathsep.join([bins.root, os.path.dirname(java_bin()), old['PATH']]), FAKE_SSH_LOG=bins.path('log'), FAKE_MOUNT=d.root, FAKE_SERVER=server.root, FAKE_HOME=bins.root)
    bins.write('.profile', ('PATH="%s:%s:$PATH"\n' % (bins.root, os.path.dirname(java_bin()))).encode())         # login shells may forget the PATH
    d.write('m.c', b'#include <stdio.h>\nint main(void) { printf("built in %s\\n", __FILE__); return 0; }\n')
    d.write('bad.c', b'int main(void) { return y; }\n')
    d.write("it's.py", b'import os, sys\nprint("in", os.environ.get("IN_SSH"), os.getcwd(), sys.argv[1:])\n')
    d.write('loop.py', b'import time, os\nopen("pid", "w").write(str(os.getpid()))\ntime.sleep(100)\n')
    a = make_app(d.root, ['m.c'])
    a.remote = lambda: {'host': 'me@server', 'path': server.root, 'mount': d.root} if a.project.root == d.root else None
    languages.elsewhere = True

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        a.action_run()
        check('SSH: C is compiled on the server and runs there', pump(a, lambda: 'built in %s' % server.path('m.c') in text(), 20), (text(), a.lists['Build']))
        pump(a, lambda: not a.run_session.alive)
        a.open_file(d.path('bad.c'))
        a.action_run()
        check('SSH: messages lead to the mounted file', pump(a, lambda: any(v and v[0] == d.path('bad.c') for _, v in a.lists['Build']), 20), a.lists['Build'])
        a.open_file(d.path("it's.py"))
        rc = a.project.ensure_file_config(d.path("it's.py"), 'python')
        rc['args'] = '"a b" \'$HOME\''
        a.action_run()
        check('SSH: names and arguments with quotes', pump(a, lambda: "in yes %s ['a b', '$HOME']" % server.root in text(), 20), text())
        pump(a, lambda: not a.run_session.alive)
        a.open_file(d.path('loop.py'))
        a.action_run()
        pump(a, lambda: os.path.exists(server.path('pid')) and server.read('pid'), 20)
        pid = int(server.read('pid'))
        a.action_stop()

        def gone():
            try:
                with open('/proc/%d/stat' % pid) as f:
                    return f.read().rsplit(')', 1)[1].split()[0] == 'Z'
            except OSError:
                return True
        check('SSH: Stop ends the program on the server', pump(a, gone, 10))
        debug_in_container(a, d, text)
        a.restart_services()
        debug_in_container(a, d, text, ('java',))
        cls = os.path.join(a.project.out_dir, 'Dbg.class')
        with open(cls, 'rb') as f:
            here = f.read(8)[7]

        def java(version):
            os.chmod(bins.write('java', ('#!/bin/sh\n[ "$1" = -version ] && { echo \'openjdk version "%s"\' >&2; exit; }\nexec "%s" "$@"\n' % (version, java_bin())).encode()), 0o755)
        java('17.0.1')
        a.restart_services()
        check('SSH: the checks know the Java of the server', pump(a, lambda: a.project.java_there == 17, 20))
        debug_in_container(a, d, text, ('java',))
        with open(cls, 'rb') as f:
            there = f.read(8)[7]
        check('SSH: compiled for the Java of the server', (here, there) == (a.project.jdk_major + 44, 61) and '--enable-preview' not in text(), (here, there))
        java('11.0.1')
        a.restart_services()
        a.action_debug()
        check('SSH: the debugger says which Java it needs', pump(a, lambda: 'needs Java 17' in a.status_text + text(), 20), (a.status_text, text()))
        a.debug and a.debug.stop()
        check('SSH: it ends', pump(a, lambda: not a.debug.active and not a.debug.backend.program.alive, 20), a.debug.state)
        os.remove(bins.path('java'))
        a.restart_services()
        pump(a, lambda: a.project.java_there == a.project.jdk_major, 20)
        place = {os.path.basename(p): a.there(p) for p in (d.path('dbg.py'), '/usr/x')}
        check('SSH: paths there and here', place == {'dbg.py': server.path('dbg.py'), 'x': '/usr/x'} and a.here(server.path('a/b')) == d.path('a/b') and a.here(None) is None and
              a.here('/bin/x') == '/bin/x', place)
        if shutil.which('gdb'):
            real, a.there_is = a.there_is, lambda program: False
            a.open_file(d.path('m.c'))
            a.breakpoints.clear()
            a.toggle_breakpoint(1)
            a.action_debug()
            check('SSH: a server without gdb', pump(a, lambda: a.popups, 20) and 'no gdb on the server' in a.popups[-1].message)
            before = bins.read('log')
            press(a, 'Debug on This Computer')
            check('SSH: the program is debugged on this computer', pump(a, lambda: a.debug and a.debug.suspended, 30) and bins.read('log') == before, (a.status_text, bins.read('log')[len(before):]))
            a.debug and a.debug.stop()
            a.there_is, a.debug_here = real, None
        a.stop_services()
    finally:
        languages.elsewhere = False
        os.environ.clear()
        os.environ.update(old)


def real_container_test():
    """With the real Docker of the CI machine (downloads an image)."""
    from tidea import containers
    tool = containers.engine()
    if not os.environ.get('CI') or not tool or subprocess.run([tool, 'info'], capture_output=True).returncode:
        print('  skip  no Docker, or not on a CI machine')
        return
    d = Dir()
    d.write('a.py', b'import os\nopen("made.txt", "w").write("x")\nprint("system", open("/etc/os-release").read().split()[0], os.getcwd())\n')
    d.write('loop.py', b'import time\nprint("started", flush=True)\ntime.sleep(300)\n')
    a = make_app(d.root, ['a.py'])

    def text():
        return ''.join(t for line in a.run_console.snapshot() for _, t in line)
    try:
        a.choose_container({'image': 'python:3-alpine'})
        check('Docker: the container starts', pump(a, lambda: a.container, 180), a.build_console.snapshot())
        name = a.container['name']
        a.action_run()
        pump(a, lambda: a.run_session and not a.run_session.alive, 30)
        check('Docker: a program runs in it', 'Alpine' in text() and d.root in text(), text())
        check('Docker: its files belong to the user', os.stat(d.path('made.txt')).st_uid == os.getuid())
        debug_in_container(a, d, text, ('python',))
        a.open_file(d.path('loop.py'))
        a.action_run()
        pump(a, lambda: 'started' in text(), 30)
        a.action_stop()
        check('Docker: Stop ends the program', pump(a, lambda: 'loop.py' not in subprocess.run([tool, 'top', name], capture_output=True, text=True).stdout, 15))
    finally:
        a.stop_services()
        subprocess.run([tool, 'rm', '-f', containers.container_name(d.root, containers.plan(d.root, {'image': 'python:3-alpine'}))], capture_output=True)
    if containers.compose_tool(tool):
        d = Dir()
        d.write('compose.yml', b'services:\n  app:\n    image: python:3-alpine\n    depends_on: [other]\n  other:\n    image: python:3-alpine\n    command: sleep 600\n')
        d.write('a.py', b'import socket\nprint("found", bool(socket.gethostbyname("other")))\n')
        a = make_app(d.root, ['a.py'])
        try:
            a.choose_container({'compose': 'compose.yml', 'service': 'app'})
            check('Docker Compose: the service starts', pump(a, lambda: a.container, 180), (a.status_text, getattr(a, 'build_console', None) and a.build_console.snapshot()[-8:]))
            a.action_run()
            check('Docker Compose: it sees the other service', pump(a, lambda: 'found True' in text(), 60), text())
        finally:
            a.stop_services()
    for image, langs in (('python:3', ('c',)), ('node:22-alpine', ('javascript',)), ('eclipse-temurin:25', ('java',))):
        d = Dir()
        a = make_app(d.root, services=True)
        name = None
        try:
            a.choose_container({'image': image})
            check('Docker: %s starts' % image, pump(a, lambda: a.container, 300), a.build_console.snapshot()[-5:])
            name = a.container['name']
            debug_in_container(a, d, text, langs)
        finally:
            a.stop_services()
            if name:
                subprocess.run([tool, 'rm', '-f', name], capture_output=True)


def main():
    for title, fn in (('Files on disk', format_tests), ('Changes by other programs', conflict_tests), ('Crash recovery', recovery_tests),
                      ('Project-wide edits', project_edit_tests), ('Git and encodings', git_encoding_tests), ('Undo', undo_tests), ('JSON, YAML, TOML, CSS, HTML', markup_tests), ('Vim mode', vim_tests),
                      ('Interactive rebase', rebase_tests), ('Speed', speed_tests), ('Big projects', index_tests), ('Program output and terminal', output_tests), ('Settings', settings_tests), ('Project panel', project_panel_tests), ('Moving files', move_tests), ('Indentation and .editorconfig', editorconfig_tests), ('Cloning', clone_tests), ('Trusted projects', trust_tests), ('Tests on save', tests_on_save_tests), ('Running programs', live_debug_tests), ('SQL', sql_tests), ('Worktrees and bisect', worktree_tests), ('Notebooks', notebook_tests), ('Several folders', folder_tests), ('Databases', database_tests), ('Search everywhere', search_tests),
                      ('Assembly', assembly_editor_tests), ('Debugger connections', connection_tests), ('Compilers', toolchain_tests),
                      ('AI assistants', assistant_tests), ('Language servers', server_tests), ('Clipboard and terminal', terminal_tests), ('Containers', container_tests), ('Projects on a server', ssh_tests), ('Docker', real_container_test), ('Debugging one test', test_debug_tests), ('Files before the edits of OpenCode', snapshot_tests),
                      ('Russian', lambda: translation_tests.run(check))):
        print(title)
        try:
            fn()
        except Exception:               # the other tests still say something
            traceback.print_exc(file=sys.stdout)
            check('%s: no exception' % title, False)
    shutil.rmtree(HOME, ignore_errors=True)
    print('\n%s' % ('EDITOR TESTS PASSED' if not FAILS else 'FAILED: %s' % ', '.join(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
