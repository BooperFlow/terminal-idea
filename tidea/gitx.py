"""Git extras: three-way merge conflict resolver, committing selected hunks, stash, branch actions and compare."""
import os
import shutil
import subprocess
import re
import tempfile
import threading

from . import textfile
from .i18n import tr
from .util import clip, pad, rel, shorten_home, swidth
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup, Popup, TextViewer, draw_box


# ====================================================================== conflict parsing
def parse_conflicts(text):
    """Split a file with conflict markers into segments: ('text', [lines]) or ('conflict', ours, base, theirs, label_ours, label_theirs)."""
    lines = text.split('\n')
    segs, buf = [], []
    i, n = 0, len(lines)
    while i < n:
        l = lines[i]
        if l.startswith('<<<<<<<'):
            j = i + 1
            ours, base, theirs = [], None, []
            cur = ours
            label_o = l[7:].strip()
            label_t = ''
            ok = False
            while j < n:
                lj = lines[j]
                if lj.startswith('|||||||') and cur is ours:
                    base = []
                    cur = base
                elif lj.startswith('=======') and cur is not theirs:
                    cur = theirs
                elif lj.startswith('>>>>>>>') and cur is theirs:
                    label_t = lj[7:].strip()
                    ok = True
                    break
                else:
                    cur.append(lj)
                j += 1
            if ok:
                if buf:
                    segs.append(('text', buf))
                    buf = []
                segs.append(('conflict', ours, base, theirs, label_o, label_t))
                i = j + 1
                continue
        buf.append(l)
        i += 1
    if buf or not segs:
        segs.append(('text', buf))
    return segs


def has_conflicts(text):
    return any(s[0] == 'conflict' for s in parse_conflicts(text))


def resolve_text(segs, choices):
    """choices: {conflict index: 'ours' | 'theirs' | 'both' | 'both_rev' | None (keep markers)}."""
    out = []
    k = 0
    for s in segs:
        if s[0] == 'text':
            out += s[1]
            continue
        _, ours, base, theirs, lo, lt = s
        c = choices.get(k)
        if c == 'ours':
            out += ours
        elif c == 'theirs':
            out += theirs
        elif c == 'both':
            out += ours + theirs
        elif c == 'both_rev':
            out += theirs + ours
        else:
            out += ['<<<<<<< ' + lo] + ours + ((['||||||| base'] + base) if base is not None else []) + ['======='] + theirs + ['>>>>>>> ' + lt]
        k += 1
    return '\n'.join(out)


class MergePopup(Popup):
    """Three columns: yours | result | theirs. ←/→ accept a side, b both, u undo, Enter/s save."""
    translate = False

    def __init__(self, app, path, text, on_save):
        self.app, self.path, self.on_save = app, path, on_save
        self.segs = parse_conflicts(text)
        self.conflicts = [i for i, s in enumerate(self.segs) if s[0] == 'conflict']
        self.choices = {}
        self.cur = 0
        self.scroll = 0
        self.rect = (0, 0, 0, 0)

    def key(self, app, k):
        n = len(self.conflicts)
        if k == 'Esc':
            if self.choices:
                def close():
                    self.done = True
                app.popups.append(ConfirmDialog('Merge', 'Close without saving the resolved conflicts?',
                                                [('Close', close), ('Keep editing', None)], default=1))
            else:
                self.done = True
        elif k in ('n', 'Down', 'Tab', 'F7'):
            self.cur = min(n - 1, self.cur + 1)
            self.scroll = 0
        elif k in ('p', 'Up', 'S-Tab', 'S-F7'):
            self.cur = max(0, self.cur - 1)
            self.scroll = 0
        elif k in ('Left', 'a', 'y'):
            self._choose('ours')
        elif k in ('Right', 'd', 't'):
            self._choose('theirs')
        elif k == 'b':
            self._choose('both')
        elif k == 'B':
            self._choose('both_rev')
        elif k in ('u', 'Backspace'):
            self.choices.pop(self.cur, None)
        elif k == 'A':
            for i in range(n):
                self.choices.setdefault(i, 'ours')
        elif k == 'T':
            for i in range(n):
                self.choices.setdefault(i, 'theirs')
        elif k == 'PgDn':
            self.scroll += 5
        elif k == 'PgUp':
            self.scroll = max(0, self.scroll - 5)
        elif k in ('Enter', 's', 'C-s'):
            self._save()
        return True

    def _choose(self, c):
        self.choices[self.cur] = c
        for i in range(self.cur + 1, len(self.conflicts)):
            if i not in self.choices:
                self.cur = i
                break

    def _save(self):
        left = len(self.conflicts) - len(self.choices)
        text = resolve_text(self.segs, self.choices)

        def save():
            self.done = True
            self.on_save(text, left == 0)
        if left:
            self.app.popups.append(ConfirmDialog('Merge', '%d conflict%s not resolved yet. Save anyway (markers stay in the file)?' % (
                left, '' if left == 1 else 's'), [('Save', save), ('Keep resolving', None)], default=1))
        else:
            save()

    def draw(self, app):
        t = app.theme
        w, h = app.W - 2, app.H - 2
        y, x = 1, 1
        self.rect = (y, x, h, w)
        n = len(self.conflicts)
        draw_box(app, y, x, h, w, 'Merge Conflicts — %s   (%d of %d, %d resolved)' % (
            rel(self.path, app.project.root), min(self.cur + 1, n), n, len(self.choices)))
        if not n:
            app.put(y + 2, x + 2, 'No conflict markers in this file.', t.attr('dim', 'popup_bg', 'i'))
            return None
        seg = self.segs[self.conflicts[self.cur]]
        _, ours, base, theirs, lo, lt = seg
        cw_ = (w - 4) // 3
        cols = [('Yours  (%s)' % (lo or 'HEAD'), ours, 'diff_del_bg' if self.choices.get(self.cur) in ('theirs',) else 'diff_add_bg' if self.choices.get(self.cur) in ('ours', 'both', 'both_rev') else 'bg'),
                ('Result', None, 'bg'),
                ('Theirs  (%s)' % (lt or 'incoming'), theirs, 'diff_del_bg' if self.choices.get(self.cur) in ('ours',) else 'diff_add_bg' if self.choices.get(self.cur) in ('theirs', 'both', 'both_rev') else 'bg')]
        # context before the conflict
        idx = self.conflicts[self.cur]
        before = self.segs[idx - 1][1][-4:] if idx > 0 and self.segs[idx - 1][0] == 'text' else []
        after = self.segs[idx + 1][1][:4] if idx + 1 < len(self.segs) and self.segs[idx + 1][0] == 'text' else []
        c = self.choices.get(self.cur)
        result = {'ours': ours, 'theirs': theirs, 'both': ours + theirs, 'both_rev': theirs + ours}.get(c)
        body_h = h - 6
        for ci, (title, lines, bgk) in enumerate(cols):
            cx = x + 1 + ci * (cw_ + 1)
            app.put(y + 1, cx, pad(' ' + title, cw_), t.attr('bright', 'header_bg', 'b'))
            if ci == 1:
                if result is None:
                    show = [('?', '  ← accept yours (←/a)   accept theirs (→/d) →'), ('?', '  b: both (yours first) · B: theirs first'), ('?', '  u: undo')]
                else:
                    show = [('+', l) for l in result]
                rows = [(' ', l) for l in before] + show + [(' ', l) for l in after]
            else:
                rows = [(' ', l) for l in before] + [('!', l) for l in lines] + [(' ', l) for l in after]
            for r in range(body_h):
                ri = r + self.scroll
                yy = y + 2 + r
                if ri >= len(rows):
                    app.put(yy, cx, ' ' * cw_, t.attr('fg', 'bg'))
                    continue
                kind, text = rows[ri]
                bg = bgk if kind == '!' else ('diff_add_bg' if kind == '+' else 'bg')
                col = 'dim' if kind in (' ', '?') else 'fg'
                app.put(yy, cx, pad(' ' + text.replace('\t', '    '), cw_), t.attr(col, bg, 'i' if kind == '?' else ''))
        foot = '←/a yours · →/d theirs · b both · u undo · n/p next/prev · A/T all yours/theirs · Enter save · Esc close'
        app.put(y + h - 2, x + 2, clip(foot, w - 4), t.attr('dim', 'popup_bg'))
        # progress of all conflicts
        dots = ''.join('●' if i in self.choices else '○' for i in range(n))[:w - 6]
        app.put(y + h - 3, x + 2, dots, t.attr('accent', 'popup_bg'))
        return None

    def mouse(self, app, y, x, bstate):
        from . import term
        if bstate & term.BUTTON4_PRESSED:
            self.scroll = max(0, self.scroll - 3)
        elif bstate & term.BUTTON5_PRESSED:
            self.scroll += 3
        elif bstate & term.BUTTON1_PRESSED:
            py, px, h, w = self.rect
            cw_ = (w - 4) // 3
            col = (x - px - 1) // (cw_ + 1)
            if py + 1 < y < py + h - 3:
                if col == 0:
                    self._choose('ours')
                elif col == 2:
                    self._choose('theirs')
        return True


# ====================================================================== hunks
def diff_hunks(diff_text):
    """Unified diff of one file -> (header lines, [hunk lines])."""
    header, hunks, cur = [], [], None
    for line in diff_text.split('\n'):
        if line.startswith('@@'):
            cur = [line]
            hunks.append(cur)
        elif cur is None:
            if line:
                header.append(line)
        else:
            cur.append(line)
    for h in hunks:
        while h and h[-1] == '':
            h.pop()
    return header, hunks


def hunk_patch(header, hunks):
    return '\n'.join(header + [l for h in hunks for l in h]) + '\n'


class HunkPopup(Popup):
    """Pick the hunks of one file to commit."""
    translate = False

    def __init__(self, title, hunks, selected, on_ok):
        self.title, self.hunks, self.on_ok = title, hunks, on_ok
        self.sel = set(selected)
        self.cur = 0
        self.top = 0

    def key(self, app, k):
        n = len(self.hunks)
        if k == 'Esc':
            self.done = True
        elif k in ('Up', 'p'):
            self.cur = max(0, self.cur - 1)
        elif k in ('Down', 'n'):
            self.cur = min(n - 1, self.cur + 1)
        elif k == ' ':
            self.sel ^= {self.cur}
            self.cur = min(n - 1, self.cur + 1)
        elif k == 'C-a':
            self.sel = set() if len(self.sel) == n else set(range(n))
        elif k == 'Enter':
            self.done = True
            self.on_ok(sorted(self.sel))
        return True

    def draw(self, app):
        t = app.theme
        w, h = app.W - 4, app.H - 2
        y, x = 1, 2
        draw_box(app, y, x, h, w, '%s — %d of %d changes selected' % (self.title, len(self.sel), len(self.hunks)))
        rows = []
        for i, hk in enumerate(self.hunks):
            rows.append((i, 'H', hk[0]))
            for l in hk[1:]:
                rows.append((i, l[:1] or ' ', l[1:]))
        start = next((j for j, r in enumerate(rows) if r[0] == self.cur), 0)
        body = h - 3
        if start < self.top:
            self.top = start
        if start >= self.top + body - 3:
            self.top = max(0, start - 2)
        for r in range(body):
            j = self.top + r
            if j >= len(rows):
                break
            i, kind, text = rows[j]
            yy = y + 1 + r
            if kind == 'H':
                box = '[x]' if i in self.sel else '[ ]'
                a = t.attr('white', 'popup_sel' if i == self.cur else 'header_bg', 'b')
                app.put(yy, x + 1, pad(' %s %s' % (box, text), w - 2), a)
                continue
            bg = {'+': 'diff_add_bg', '-': 'diff_del_bg'}.get(kind, 'popup_bg')
            app.put(yy, x + 1, pad(' %s %s' % (kind, text.replace('\t', '    ')), w - 2),
                    t.attr('fg' if i in self.sel else 'dim', bg))
        app.put(y + h - 2, x + 2, 'Space: include/exclude · ↑↓ move · Ctrl+A: all · Enter: OK · Esc', t.attr('dim', 'popup_bg'))
        return None


def clone_url(text):
    """What the user typed -> an address for git clone, or None."""
    text = re.sub(r'^git clone\s+', '', text.strip())
    if not text or text.startswith('-') or re.search(r'\s', text) and not os.path.exists(os.path.expanduser(text)):
        return None
    if os.path.exists(os.path.expanduser(text)):
        return os.path.expanduser(text)
    return 'https://github.com/%s' % text if re.fullmatch(r'[\w.-]+/[\w.-]+', text) else text


class GitMixin:
    # ================================================================ cloning
    def clone_dialog(self):
        git = shutil.which('git')
        start = os.path.dirname(self.project.root) if self.project else os.getcwd()

        def ok(vals):
            url, folder = clone_url(vals[0]), os.path.expanduser(vals[1].strip())
            if not git:
                return 'git is not installed'
            if not url:
                return 'Type the address of a repository'
            name = re.sub(r'\.git$', '', re.split(r'[/\\:]', url.rstrip('/\\'))[-1])
            target = os.path.join(folder, name)
            if not name or name in ('.', '..'):
                return 'Type the address of a repository'
            if os.path.exists(target) and (not os.path.isdir(target) or os.listdir(target)):
                return '%s already exists and is not empty' % shorten_home(target)
            self.post(lambda: self.clone(git, url, target))
        self.popups.append(InputDialog('Clone Repository', [Field('Address, or owner/name on GitHub:', ''), Field('Into the folder:', shorten_home(start), path=True)], ok, width=72))

    def clone(self, git, url, target):
        """git gets the whole terminal: it shows its progress and may ask for a password."""
        self.term.suspend()
        print('\ngit clone %s\n' % url, flush=True)
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            rc = subprocess.call([git, 'clone', '--recurse-submodules', '--', url, target])
            if rc:
                input('\n%s ' % tr('Not cloned. Press Enter to return.'))
        except (OSError, EOFError, KeyboardInterrupt) as e:
            rc = e or 1
        finally:
            self.term.resume()
            self.resync_terminal()
        if rc:
            self.status('Not cloned: %s' % url, error=True)
        else:
            self.open_project(target)

    # ================================================================ commit with hunks and a Claude message
    def git_commit_dialog(self):
        g = self.git_ok()
        if not g:
            return
        self.save_all(quiet=True)
        self.git_refresh()
        conflicted = [p for xy, p in getattr(self, 'git_items', []) if 'U' in xy or xy in ('AA', 'DD')]
        if conflicted:
            self.status('Resolve the merge conflicts first (Git > Resolve Conflicts…)', error=True)
            self.resolve_conflicts()
            return
        paths = [p for _, p in getattr(self, 'git_items', []) if p in self.git_checked]
        if not paths:
            self.status('Nothing to commit')
            return
        partial = {p: s for p, s in getattr(self, 'git_partial', {}).items() if p in paths}

        def ok(vals):
            msg, how = vals[0].strip(), vals[1]
            full = getattr(dialog, 'full_message', '')
            if full and full.split('\n')[0].strip() == msg:
                msg = full
            if not msg:
                return 'Enter a commit message'
            amend = how == 'Amend last commit'
            if partial:
                rc, out, err = self._commit_partial(g, paths, partial, msg, amend)
            else:
                rc, out, err = g.commit(paths, msg, amend=amend)
            if rc != 0:
                text = (err or out)
                if 'tell me who you are' in text.lower() or 'auto-detect email' in text.lower() or 'autodetect email' in text.lower():
                    self.post(lambda: self.git_identity_dialog(then=lambda: self.git_commit_dialog()))
                    return 'git does not know your name and e-mail yet — set them in the next window'
                return text.strip().splitlines()[-1][:200] if text.strip() else 'git commit failed'
            self.git_partial = {}
            self.status('Committed %d file%s%s' % (len(paths), '' if len(paths) == 1 else 's', ' (selected changes)' if partial else ''))
            self.git_refresh()
            if how == 'Commit and Push':
                self.git_push()
        names = ', '.join(rel(p, self.project.root) for p in paths[:4]) + ('…' if len(paths) > 4 else '')
        dialog = InputDialog('Commit %d file%s: %s' % (len(paths), '' if len(paths) == 1 else 's', names),
                             [Field('Commit message:', ''), Field('Action:', choices=['Commit', 'Commit and Push', 'Amend last commit'])],
                             ok, width=90, buttons=[('✦ Generate message Ctrl+G', 'C-g', lambda d: self.claude_commit_message(d, paths)),
                                                    ('Select changes… Ctrl+T', 'C-t', lambda d: (setattr(d, 'done', True), self.git_select_hunks(paths[0])))],
                             hint=('%d file%s with selected changes only' % (len(partial), '' if len(partial) == 1 else 's')) if partial else
                             self.ai('Ctrl+G: Claude writes the message from the diff'))
        self.popups.append(dialog)

    def git_identity_dialog(self, then=None):
        """Set git user.name / user.email (global), suggesting the private GitHub no-reply address."""
        g = self.git_ok(quiet=True)
        run = g.run if g else None
        name = run(['config', 'user.name'])[1].strip() if run else ''
        email = run(['config', 'user.email'])[1].strip() if run else ''
        if not email and shutil.which('gh'):
            try:
                r = subprocess.run(['gh', 'api', 'user', '--jq', '"\\(.id)+\\(.login)|\\(.name // .login)"'],
                                   capture_output=True, text=True, timeout=15)
                if r.returncode == 0 and '|' in r.stdout:
                    idlogin, gname = r.stdout.strip().split('|', 1)
                    email = '%s@users.noreply.github.com' % idlogin
                    name = name or gname
            except (OSError, subprocess.TimeoutExpired):
                pass

        def ok(vals):
            n, e, scope = vals[0].strip(), vals[1].strip(), vals[2]
            if not n or '@' not in e:
                return 'Enter a name and an e-mail address'
            args = ['config'] + (['--global'] if scope.startswith('all') else [])
            for k, v in (('user.name', n), ('user.email', e)):
                rc, out, err = (run or (lambda a: (1, '', 'git not found')))(args + [k, v])
                if rc != 0:
                    return err.strip()[-200:] or 'git config failed'
            self.status('Git identity: %s <%s>' % (n, e))
            if then:
                self.post(then)
        self.popups.append(InputDialog('Git identity (shown in your commits)', [
            Field('Name:', name), Field('E-mail:', email),
            Field('Use for:', choices=['all repositories (git config --global)', 'this repository only'])], ok, width=80,
            hint='Tip: the GitHub no-reply address (ID+login@users.noreply.github.com) keeps your real e-mail private'))

    def _commit_partial(self, g, paths, partial, msg, amend):
        """Stage whole files plus only the chosen hunks of partially selected files, then commit the index."""
        rc, out, err = g.run(['reset', '-q'])
        whole = [p for p in paths if p not in partial]
        if whole:
            rc, out, err = g.add(whole)
            if rc != 0:
                return rc, out, err
        for p, chosen in partial.items():
            rc, diff, err = g.run_bytes(['diff', '--no-color', '--', g.rel(p)])
            header, hunks = diff_hunks(diff.decode('utf-8', 'surrogateescape'))     # the patch must match byte for byte
            pick = [hunks[i] for i in chosen if i < len(hunks)]
            if not pick:
                continue
            fd, tmp = tempfile.mkstemp(suffix='.patch')
            with os.fdopen(fd, 'w', encoding='utf-8', errors='surrogateescape', newline='') as f:
                f.write(hunk_patch(header, pick))
            rc, out, err = g.run(['apply', '--cached', '--recount', tmp])
            os.remove(tmp)
            if rc != 0:
                return rc, out, err
        r = g.run(['commit', '-m', msg] + (['--amend'] if amend else []))
        g.refresh_head()
        return r

    def git_select_hunks(self, path=None):
        g = self.git_ok()
        if not g:
            return
        items = self.lists.get('Git', [])
        if path is None:
            sel = self.list_sel.get('Git', 0)
            target = items[sel][1] if 0 <= sel < len(items) else None
            path = target[1] if target and target[0] == 'git' else (self.buf.path if self.buf else None)
        if not path:
            return
        rc, diff, err = g.run(['diff', '--no-color', '--', g.rel(path)])
        header, hunks = diff_hunks(diff)
        if not hunks:
            self.status('No unstaged changes in %s (new files are committed whole)' % os.path.basename(path))
            return
        cur = getattr(self, 'git_partial', {}).get(path)
        selected = cur if cur is not None else range(len(hunks))

        def ok(chosen):
            parts = self.git_partial = getattr(self, 'git_partial', {})
            if len(chosen) == len(hunks):
                parts.pop(path, None)
            else:
                parts[path] = chosen
                if not chosen:
                    self.git_checked.discard(path)
                    parts.pop(path, None)
                else:
                    self.git_checked.add(path)
            self.git_refresh()
            self.status('%s: %d of %d changes will be committed' % (os.path.basename(path), len(chosen), len(hunks)))
        self.popups.append(HunkPopup('Changes to commit — %s' % rel(path, self.project.root), hunks, selected, ok))

    def git_refresh(self):
        super().git_refresh()
        parts = getattr(self, 'git_partial', {})
        rows = self.lists.get('Git', [])
        for segs, target in rows:
            if target and target[0] == 'git':
                xy = target[2]
                if target[1] in parts:
                    segs.append(('  (selected changes)', 'accent', ''))
                if 'U' in xy or xy in ('AA', 'DD'):
                    segs.append(('  Enter: resolve conflicts', 'red', 'b'))
        if rows and len(rows[0][0]) == 3:
            rows[0][0][-1] = (rows[0][0][-1][0] + ' · h hunks · S stash', 'dim', '')

    def git_key(self, k):
        items = self.lists.get('Git', [])
        sel = self.list_sel.get('Git', 0)
        target = items[sel][1] if 0 <= sel < len(items) else None
        if k == 'h':
            self.git_select_hunks()
            return True
        if k == 'S':
            self.git_stash()
            return True
        if k == 'Enter' and target and target[0] == 'git' and ('U' in target[2] or target[2] in ('AA', 'DD')):
            self.merge_file(target[1])
            return True
        return super().git_key(k)

    # ================================================================ conflicts
    def resolve_conflicts(self):
        g = self.git_ok()
        if not g:
            return
        self.git_refresh()
        files = [p for xy, p in getattr(self, 'git_items', []) if 'U' in xy or xy in ('AA', 'DD')]
        if not files:
            for b in self.buffers:
                if b.path and has_conflicts(b.text()):
                    files.append(b.path)
        if not files:
            self.status('No merge conflicts')
            return
        if len(files) == 1:
            self.merge_file(files[0])
            return
        items = [ListItem(rel(p, self.project.root), 'conflict', p, 'error') for p in files]
        self.popups.append(ListPopup('Files with conflicts', items, lambda it: self.merge_file(it.value), width=80))

    def merge_file(self, path):
        b = next((x for x in self.buffers if x.path == path), None)
        text = b.text() if b else '\n'.join(self._file_lines(path))
        if not has_conflicts(text):
            self.status('%s has no conflict markers' % os.path.basename(path))
            return

        def save(new_text, complete):
            self.history.record(path, text, 'before merge')
            if b is not None:
                b.snapshot('edit')
                b.lines = new_text.split('\n')
                b.changed(0)
                b.clamp()
                if not self.save_buffer(b):
                    return
            else:
                textfile.rewrite(path, new_text)
            g = self.git_ok(quiet=True)
            if complete and g:
                g.add([path])
                self.status('Resolved %s and marked it as merged (git add)' % os.path.basename(path))
            else:
                self.status('Saved %s' % os.path.basename(path))
            self.git_refresh()
        self.popups.append(MergePopup(self, path, text, save))

    # ================================================================ stash
    def git_stash(self):
        g = self.git_ok()
        if not g:
            return
        self.save_all(quiet=True)

        def ok(vals):
            msg, untracked = vals[0].strip(), vals[1] == 'yes'
            args = ['stash', 'push'] + (['-u'] if untracked else []) + (['-m', msg] if msg else [])
            rc, out, err = g.run(args)
            if rc != 0:
                return (err or out).strip()[-200:]
            self.status((out or 'Stashed').strip().splitlines()[0])
            self.check_external_changes()
            self.git_refresh()
        self.popups.append(InputDialog('Stash Changes', [Field('Message:', ''), Field('Include new (untracked) files:', choices=['no', 'yes'])],
                                       ok, width=70))

    def git_unstash(self):
        g = self.git_ok()
        if not g:
            return
        rc, out, _ = g.run(['stash', 'list', '--format=%gd\x1f%s\x1f%cr'])
        items = []
        for line in out.splitlines():
            parts = line.split('\x1f')
            if len(parts) == 3:
                items.append(ListItem(parts[0], parts[1], parts[0], 'file', right=parts[2]))
        if not items:
            self.status('No stashes')
            return

        def pick(it):
            ref = it.value

            def run(args, label):
                self.save_all(quiet=True)
                rc2, o2, e2 = g.run(args)
                self.status('%s %s' % (label, ref) if rc2 == 0 else (e2 or o2).strip()[-200:], error=rc2 != 0)
                self.check_external_changes()
                self.git_refresh()

            def show():
                rc2, o2, _ = g.run(['stash', 'show', '-p', '--stat', ref])
                self.popups.append(TextViewer('Stash %s' % ref, o2.split('\n'), width=110))
            self.popups.append(ConfirmDialog('Stash %s' % ref, it.detail,
                                             [('Pop', lambda: run(['stash', 'pop', ref], 'Popped')),
                                              ('Apply', lambda: run(['stash', 'apply', ref], 'Applied')),
                                              ('Show', show), ('Drop', lambda: run(['stash', 'drop', ref], 'Dropped')), ('Cancel', None)]))
        self.popups.append(ListPopup('Unstash Changes', items, pick, width=90))

    # ================================================================ branches
    def git_branches(self):
        g = self.git_ok()
        if not g:
            return
        cur_name = g.branch()
        items = [ListItem('+ New Branch…', '', ('new', None), 'action')]
        for cur, name in g.branches():
            items.append(ListItem(name, 'current' if cur else ('remote' if name.startswith('origin/') else 'local'), ('branch', name),
                                  'run' if cur else 'action'))

        def pick(it):
            kind, name = it.value
            if kind == 'new':
                def ok(vals):
                    rc, out, err = g.checkout(vals[0].strip(), create=True)
                    if rc != 0:
                        return err.strip()[:200]
                    self.git_refresh()
                self.popups.append(InputDialog('New Branch', [Field('Branch name:', '')], ok, width=50))
                return
            acts = [ListItem('Checkout', '', 'checkout', 'run'),
                    ListItem('Compare with %s' % cur_name, 'commits and changed files', 'compare', 'action'),
                    ListItem('Merge into %s' % cur_name, '', 'merge', 'action'),
                    ListItem('Rebase %s onto %s' % (cur_name, name), '', 'rebase', 'action'),
                    ListItem('Delete', '', 'delete', 'error')]
            if name == cur_name:
                acts = [ListItem('New branch from here…', '', 'newfrom', 'action')]

            def act(a):
                v = a.value
                self.save_all(quiet=True)
                if v == 'checkout':
                    rc, out, err = g.checkout(name)
                    self.status('Checked out %s' % name if rc == 0 else err.strip(), error=rc != 0)
                elif v == 'compare':
                    self.git_compare(name)
                    return
                elif v == 'merge':
                    rc, out, err = g.run(['merge', '--no-edit', name], timeout=180)
                    text = (out + err).strip()
                    if rc != 0 and 'CONFLICT' in text:
                        self.status('Merge has conflicts — resolve them (Git > Resolve Conflicts…)', error=True)
                        self.check_external_changes()
                        self.git_refresh()
                        self.resolve_conflicts()
                        return
                    self.status('Merged %s' % name if rc == 0 else text.splitlines()[-1][:200], error=rc != 0)
                elif v == 'rebase':
                    rc, out, err = g.run(['rebase', name], timeout=180)
                    if rc != 0:
                        g.run(['rebase', '--abort'])
                    self.status('Rebased onto %s' % name if rc == 0 else 'Rebase stopped (conflicts) and was aborted; merge instead', error=rc != 0)
                elif v == 'delete':
                    def really():
                        rc, out, err = g.run(['branch', '-d', name])
                        self.status('Deleted %s' % name if rc == 0 else (err or out).strip()[-200:], error=rc != 0)
                    self.popups.append(ConfirmDialog('Delete branch', 'Delete branch %s?' % name, [('Delete', really), ('Cancel', None)],
                                                     default=1, danger=True))
                    return
                elif v == 'newfrom':
                    pick(ListItem('', '', ('new', None)))
                    return
                self.check_external_changes()
                self.git_refresh()
            self.popups.append(ListPopup('Branch %s' % name, acts, act, filterable=False, width=60))
        self.popups.append(ListPopup('Branches', items, pick, width=70))

    def git_compare(self, other):
        from .diffview import DiffPopup
        g = self.git_ok()
        if not g:
            return
        rc, ahead, _ = g.run(['log', '--format=%h %s', 'HEAD..' + other, '-n', '100'])
        rc, behind, _ = g.run(['log', '--format=%h %s', other + '..HEAD', '-n', '100'])
        rc, files, _ = g.run(['diff', '--name-status', 'HEAD...' + other])
        items = []
        if ahead.strip():
            items.append(ListItem('Commits in %s but not in HEAD' % other, sep=True))
            items += [ListItem(l, '', ('commit', l.split()[0]), 'file') for l in ahead.strip().splitlines()]
        if behind.strip():
            items.append(ListItem('Commits in HEAD but not in %s' % other, sep=True))
            items += [ListItem(l, '', ('commit', l.split()[0]), 'file') for l in behind.strip().splitlines()]
        if files.strip():
            items.append(ListItem('Changed files (%s vs merge base)' % other, sep=True))
            for l in files.strip().splitlines():
                parts = l.split('\t')
                if len(parts) >= 2:
                    items.append(ListItem(parts[-1], {'M': 'modified', 'A': 'added', 'D': 'deleted'}.get(parts[0][:1], parts[0]),
                                          ('file', parts[-1]), 'file'))
        if not items:
            self.status('%s and HEAD are the same' % other)
            return

        def pick(it):
            kind, v = it.value
            if kind == 'commit':
                rc2, out, _ = g.run(['show', '--stat', '--format=%h %an %ad%n%n%s%n%n%b', '--date=short', v])
                self.popups.append(TextViewer('Commit %s' % v, out.split('\n'), width=100))
            else:
                rc2, old, _ = g.run(['show', 'HEAD:' + v])
                rc3, new, _ = g.run(['show', other + ':' + v])
                self.popups.append(DiffPopup('%s: HEAD → %s' % (v, other), old if rc2 == 0 else '', new if rc3 == 0 else '', 'HEAD', other))
        self.popups.append(ListPopup('Compare HEAD with %s' % other, items, pick, width=100))


class RemoteMixin:
    """Push needs a remote: add one, or create the GitHub repository (gh) when the project has none."""

    def git_push(self):
        g = self.git_ok()
        if not g:
            return
        rc, out, _ = g.run(['remote'])
        if rc == 0 and not out.strip():
            self.git_remote_dialog(then_push=True)
            return
        return super().git_push()

    def git_remote_dialog(self, then_push=False):
        g = self.git_ok()
        if not g:
            return
        rc, out, _ = g.run(['remote', '-v'])
        current = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                current[parts[0]] = parts[1]
        name = os.path.basename(g.root)
        items = []
        for r, url in current.items():
            items.append(ListItem('%s  →  %s' % (r, url), 'Enter: change the URL', ('edit', r, url), 'action'))
        items.append(ListItem('+ Add a remote by URL…', 'e.g. https://github.com/you/repo.git', ('add', 'origin', ''), 'action'))
        if shutil.which('gh'):
            items.append(ListItem('+ Create a private GitHub repository "%s" and push' % name, 'gh repo create', ('gh', 'private', name), 'run'))
            items.append(ListItem('+ Create a public GitHub repository "%s" and push' % name, 'gh repo create', ('gh', 'public', name), 'run'))

        def pick(it):
            kind, a, b = it.value
            if kind == 'gh':
                self._gh_create(g, a, b)
                return

            def ok(vals):
                rname, url = vals[0].strip() or 'origin', vals[1].strip()
                if not url:
                    return 'Enter the repository URL'
                args = ['remote', 'set-url', rname, url] if rname in current else ['remote', 'add', rname, url]
                rc2, o2, e2 = g.run(args)
                if rc2 != 0:
                    return (e2 or o2).strip()[-200:]
                self.status('Remote %s → %s' % (rname, url))
                self.git_refresh()
                if then_push:
                    self.post(self.git_push)
            self.popups.append(InputDialog('Git Remote', [Field('Name:', a), Field('URL:', b)], ok, width=80,
                                           hint='GitHub: https://github.com/USER/REPO.git (sign in once with: gh auth login)'))
        title = 'This project has no remote — where should Push send it?' if then_push else 'Git Remotes'
        self.popups.append(ListPopup(title, items, pick, width=100))

    def _gh_create(self, g, visibility, name):
        self.status('Creating the GitHub repository %s…' % name)

        def work():
            try:
                r = subprocess.run(['gh', 'repo', 'create', name, '--' + visibility, '--source', g.root, '--remote', 'origin', '--push'],
                                   capture_output=True, text=True, cwd=g.root, timeout=300)
                ok, msg = r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()
            except (OSError, subprocess.TimeoutExpired) as e:
                ok, msg = False, [str(e)]
            text = msg[-1] if msg else ''
            self.post(lambda: (self.status(('Created and pushed: %s' % text) if ok else ('GitHub: %s' % text), error=not ok),
                               self.git_refresh()))
        threading.Thread(target=work, daemon=True).start()
