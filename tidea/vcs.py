"""Local history and git commands."""
import os
import re

from . import notebook, textfile
from .buffer import Buffer
from .util import rel
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup, TextViewer


NEEDS_ANSWER = re.compile(r'terminal prompts disabled|could not read (?:Username|Password)|Permission denied \(|Host key verification failed|Authentication failed|askpass')


class VcsMixin:
    # ================================================================ local history
    def local_history(self):
        from .diffview import DiffPopup, diff_stats
        import time as _t
        b = self.buf
        if not b or not b.path:
            self.status('Local history is kept for saved files')
            return
        snaps = self.history.list(b.path)
        if not snaps:
            self.status('No local history for %s yet (snapshots are taken on every save)' % b.name)
            return
        cur = b.lines
        items = []
        for sn in snaps[:60]:
            try:
                old = self.history.read(sn).split('\n')
            except OSError:
                continue
            add, rem = diff_stats(old, cur)
            items.append(ListItem(_t.strftime('%Y-%m-%d %H:%M:%S', _t.localtime(sn['time'])), sn['label'], sn, 'file',
                                  right='+%d −%d vs now' % (rem, add)))

        def pick(it):
            text = self.history.read(it.value)

            def revert():
                b.set_text(text)
                self.status('%s reverted to %s (Ctrl+Z undoes)' % (b.name, it.label))
            self.popups.append(DiffPopup('Local history — %s' % b.name, text, b.text(), it.label + ' (' + it.detail + ')',
                                         'current', buttons=[('Revert to this version', 'r', revert)],
                                         on_jump=lambda r: b.move_to(r, 0)))
        self.popups.append(ListPopup('Local History — %s' % b.name, items, pick, width=80))

    # ================================================================ git
    def git_ok(self, quiet=False):
        g = getattr(self, 'git', None)
        if g is None or not g.exe:
            if not quiet:
                self.status('git is not installed', error=True)
            return None
        if not g.available:
            if not quiet:
                def init():
                    rc, out, err = g.init(self.project.root)
                    self.status('Initialized a git repository' if rc == 0 else err.strip(), error=rc != 0)
                self.popups.append(ConfirmDialog('Git', 'This project is not a git repository. Create one?',
                                                 [('git init', init), ('Cancel', None)]))
            return None
        return g

    def vcs_marks(self, b):
        g = getattr(self, 'git', None)
        if g and b.path and not (g.available and b.path.startswith(g.root)):
            g = self.folder_git(b.path)
        if not g or not g.available or not b.path:
            return {}, set()
        return self.overlay(b, 'git', (b.version, g.head, self.vcs_stamp), lambda s: g.line_changes(s.path, s.lines), ({}, set()))

    def git_refresh(self):
        g = self.git_ok(quiet=True)
        if not g:
            self.lists['Git'] = [([('Not a git repository — Git > Init Repository, or run "git init".', 'dim', 'i')], None)]
            return
        g.refresh_head()
        header, items = g.status()
        self.vcs_stamp += 1                  # commits and checkouts change the marks
        sel = getattr(self, 'git_checked', None)
        if sel is None:
            sel = self.git_checked = set()
        paths = [p for _, p in items]
        self.git_items = items
        if not sel or not sel & set(paths):
            sel.clear()
            sel.update(paths)
        rows = [([('⎇ ', 'accent', 'b'), (header or g.branch(), 'bright', 'b'),
                  ('   Space select · Enter diff · Ctrl+K commit · r rollback · P push · U pull · B branches · L log', 'dim', '')], None)]
        names = {'M': 'modified', 'A': 'added', 'D': 'deleted', 'R': 'renamed', '?': 'new', 'U': 'conflict'}
        for xy, path in items:
            code = (xy[1] if xy[1] != ' ' else xy[0])
            col = {'M': 'blue', 'A': 'green', '?': 'green', 'D': 'dim', 'U': 'red', 'R': 'blue'}.get(code, 'fg')
            rows.append(([('[x] ' if path in sel else '[ ] ', 'fg', ''), (xy.replace(' ', '·') + ' ', col, 'b'),
                          (rel(path, self.project.root), col, ''), ('  ' + names.get(code, ''), 'dim', '')], ('git', path, xy)))
        if not items:
            rows.append(([('  Nothing to commit, working tree clean', 'dim', 'i')], None))
        self.lists['Git'] = rows
        self.git_branch = g.branch()

    def git_key(self, k):
        items = self.lists.get('Git', [])
        sel = self.list_sel.get('Git', 0)
        target = items[sel][1] if 0 <= sel < len(items) else None
        if k in ('C-k', 'c'):
            self.git_commit_dialog()
        elif k in ('P', 'M-S-k'):
            self.git_push()
        elif k in ('U', 'C-t'):
            self.git_pull()
        elif k in ('B', 'b'):
            self.git_branches()
        elif k in ('F5', 'R'):
            self.git_refresh()
        elif target and target[0] == 'git':
            path, xy = target[1], target[2]
            if k == ' ':
                if path in self.git_checked:
                    self.git_checked.discard(path)
                else:
                    self.git_checked.add(path)
                self.git_refresh()
            elif k == 'Enter':
                self.git_diff(path)
            elif k == 'r':
                self.git_rollback(path, xy)
            elif k in ('l', 'L'):
                self.git_log(path)
            else:
                return False
        else:
            return False
        return True

    def git_diff(self, path=None):
        from .diffview import DiffPopup
        g = self.git_ok()
        if not g:
            return
        b = self.buf
        path = path or (b.path if b else None)
        if not path:
            return
        base = g.head_text(path) or ''
        cur_buf = next((x for x in self.buffers if x.path == path), None)
        try:
            cur = cur_buf.text() if cur_buf else Buffer.load(path).text()
        except OSError:
            cur = ''
        self.popups.append(DiffPopup('Changes — %s' % rel(path, self.project.root), base, cur, 'HEAD', 'working tree',
                                     buttons=[('Rollback', 'r', lambda: self.git_rollback(path, ' M'))],
                                     on_jump=lambda r: self.open_file(path, r, 0)))

    def git_rollback(self, path, xy=' M'):
        g = self.git_ok()
        if not g:
            return

        def do():
            cur_buf = next((x for x in self.buffers if x.path == path), None)
            try:
                self.history.record(path, notebook.file_text(path), 'before rollback')
            except OSError:
                pass
            rc, out, err = g.rollback(path, untracked=xy.strip() == '??')
            if rc == 0 and cur_buf and os.path.exists(path):
                cur_buf.reload()
            self.status('Rolled back %s' % rel(path, self.project.root) if rc == 0 else err.strip(), error=rc != 0)
            self.git_refresh()
        self.popups.append(ConfirmDialog('Rollback', 'Discard your changes in %s? (they stay in Local History)' % rel(path, self.project.root),
                                         [('Rollback', do), ('Cancel', None)], default=1, danger=True))

    def git_commit_dialog(self):
        g = self.git_ok()
        if not g:
            return
        self.save_all(quiet=True)
        self.git_refresh()
        paths = [p for _, p in getattr(self, 'git_items', []) if p in self.git_checked]
        if not paths:
            self.status('Nothing to commit')
            return

        def ok(vals):
            msg, how = vals[0].strip(), vals[1]
            if not msg:
                return 'Enter a commit message'
            rc, out, err = g.commit(paths, msg, amend=how == 'Amend last commit')
            if rc != 0:
                return (err or out).strip().splitlines()[-1][:200] if (err or out).strip() else 'git commit failed'
            self.status('Committed %d file%s' % (len(paths), '' if len(paths) == 1 else 's'))
            self.git_refresh()
            if how == 'Commit and Push':
                self.git_push()
        names = ', '.join(rel(p, self.project.root) for p in paths[:4]) + ('…' if len(paths) > 4 else '')
        self.popups.append(InputDialog('Commit %d file%s: %s' % (len(paths), '' if len(paths) == 1 else 's', names),
                                       [Field('Commit message:', ''), Field('Action:', choices=['Commit', 'Commit and Push', 'Amend last commit'])],
                                       ok, width=80))

    def _git_bg(self, label, fn, command=None):
        """command: the same for the terminal, where git can ask for a password."""
        import threading as _th
        self.status('%s…' % label)

        def work():
            rc, out, err = fn()
            text = (err or out).strip().splitlines()
            if rc and command and NEEDS_ANSWER.search(err + out):
                self.post(lambda: self.popups.append(ConfirmDialog('Git', '%s\n\nGit may need a password or an answer. In the terminal it can ask for it.' % text[-1],
                                                                   [('Run in Terminal', lambda: self.run_in_terminal(command)), ('Cancel', None)])))
            self.post(lambda: (self.status('%s: %s' % (label, 'done' if rc == 0 else (text[-1] if text else 'failed')), error=rc != 0),
                               self.git_refresh(), self.check_external_changes()))
        _th.Thread(target=work, daemon=True).start()

    def git_push(self):
        g = self.git_ok()
        if g:
            self._git_bg('Push', g.push, 'git push -u origin HEAD')

    def git_pull(self):
        g = self.git_ok()
        if g:
            self.save_all(quiet=True)
            self._git_bg('Update project (pull)', g.pull, 'git pull --ff-only')

    def git_branches(self):
        g = self.git_ok()
        if not g:
            return
        items = [ListItem(name, 'current' if cur else ('remote' if name.startswith('origin/') else 'local'), name,
                          'run' if cur else 'action') for cur, name in g.branches()]
        items.insert(0, ListItem('+ New Branch…', '', None, 'action'))

        def pick(it):
            if it.value is None:
                def ok(vals):
                    rc, out, err = g.checkout(vals[0].strip(), create=True)
                    if rc != 0:
                        return err.strip()[:200]
                    self.git_refresh()
                self.popups.append(InputDialog('New Branch', [Field('Branch name:', '')], ok, width=50))
                return
            self.save_all(quiet=True)
            rc, out, err = g.checkout(it.value)
            self.status('Checked out %s' % it.value if rc == 0 else err.strip(), error=rc != 0)
            self.check_external_changes()
            self.git_refresh()
        self.popups.append(ListPopup('Branches', items, pick, width=60))

    def git_log(self, path=None):
        from .diffview import DiffPopup
        g = self.git_ok()
        if not g:
            return
        b = self.buf
        path = path or (b.path if b else None)
        entries = g.log(path)
        if not entries:
            self.status('No history')
            return
        items = [ListItem('%s  %s' % (sha, subj), '%s %s' % (date, author), sha, 'file') for sha, date, author, subj in entries]

        def pick(it):
            if not path:
                return
            new = g.show_file(it.value, path)
            old = g.show_file(it.value + '~1', path)
            self.popups.append(DiffPopup('%s — %s' % (it.value, rel(path, self.project.root)), old, new, it.value + '~1', it.value))
        self.popups.append(ListPopup('History — %s' % (rel(path, self.project.root) if path else 'project'), items, pick, width=96))

    def git_log_project(self):
        g = self.git_ok()
        if not g:
            return
        entries = g.log(None)
        items = [ListItem('%s  %s' % (sha, subj), '%s %s' % (date, author), sha, 'file') for sha, date, author, subj in entries]

        def pick(it):
            rc, out, _ = g.run(['show', '--stat', '--format=%h %an %ad%n%n%s%n%n%b', '--date=short', it.value])
            self.popups.append(TextViewer('Commit %s' % it.value, out.split('\n'), width=100))
        self.popups.append(ListPopup('Project History', items, pick, width=100))

    def git_blame(self):
        g = self.git_ok()
        b = self.buf
        if not g or not b or not b.path:
            return
        if getattr(b, 'blame', None):
            b.blame = None
            return
        res = g.blame(b.path)
        if res is None:
            self.status('No blame information (file not committed?)')
            return
        b.blame = res
        b.blame_version = b.version
