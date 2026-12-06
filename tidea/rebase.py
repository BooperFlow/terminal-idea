"""Interactive rebase (Git > Interactive Rebase…): reorder, reword, squash, fix up and drop commits of the current branch."""
import os
import shlex
import shutil

from .term import RU_TO_QWERTY
from .i18n import trm
from .util import clip, pad, swidth
from .widgets import ConfirmDialog, Field, InputDialog, Popup, draw_box
from .hooks import Part

ACTIONS = {'p': 'pick', 'r': 'reword', 's': 'squash', 'f': 'fixup', 'd': 'drop'}
# messages are joined without an editor: lines that start with # are text, not comments
REBASE = ['-c', 'core.commentChar=\x01', 'rebase']
COLORS = {'pick': 'fg', 'reword': 'accent', 'squash': 'green', 'fixup': 'green', 'drop': 'red'}


class Commit:
    def __init__(self, sha, parents, subject, body, pushed):
        self.sha, self.parents, self.subject, self.body, self.pushed = sha, parents, subject, body, pushed
        self.action = 'pick'
        self.new_subject = None


def recent_commits(g, limit=50):
    """Newest first, down to the last merge (a rebase would flatten it)."""
    rc, out, err = g.run(['log', '-n', str(limit), '--topo-order', '--format=%H%x1f%P%x1f%s%x1f%b%x1e'])
    if rc != 0:
        return []
    rc, remote, _ = g.run(['rev-list', '-n', '1', '@{upstream}'])
    unpushed = None
    if rc == 0 and remote.strip():
        unpushed = set(g.run(['rev-list', '-n', str(limit), '@{upstream}..HEAD'])[1].split())
    res = []
    for rec in out.split('\x1e'):
        parts = rec.strip('\n').split('\x1f')
        if len(parts) != 4:
            continue
        sha, parents, subject, body = parts
        if len(parents.split()) > 1:
            break
        res.append(Commit(sha, parents.split(), subject, body.strip('\n'), unpushed is not None and sha not in unpushed))
    return res


def plan(original, commits):
    """-> (commits to replay oldest first, parent of the oldest or None for the root commit); ValueError when impossible.
    original and commits are newest first; the part of the history below the first change is left alone."""
    n = len(commits)
    while n and commits[n - 1] is original[n - 1] and commits[n - 1].action == 'pick':
        n -= 1
    if not n:
        raise ValueError('Nothing to change: pick an action for a commit or move it')
    todo = commits[:n][::-1]
    kept = [c for c in todo if c.action != 'drop']
    if not kept and (n == len(commits) and not original[-1].parents):
        raise ValueError('At least one commit must stay')
    if kept and kept[0].action in ('squash', 'fixup'):
        if n == len(commits):
            raise ValueError('The oldest commit has nothing to be joined with')
        todo.insert(0, commits[n])                # join with the commit below the changed part
        n += 1
    return todo, (original[n - 1].parents or [None])[0]


def write_todo(folder, todo):
    """The instruction file for git rebase -i; new messages go to files next to it."""
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    lines = []
    for i, c in enumerate(todo):
        if c.action == 'drop':
            continue
        lines.append('%s %s' % ('pick' if c.action == 'reword' else c.action, c.sha))
        if c.action == 'reword':
            with open(os.path.join(folder, '%d.msg' % i), 'w', encoding='utf-8', newline='') as f:
                f.write(c.new_subject + ('\n\n' + c.body if c.body else '') + '\n')
            lines.append('exec git commit --amend --cleanup=whitespace -F "$(git rev-parse --git-dir)/tidea-rebase/%d.msg"' % i)
    path = os.path.join(folder, 'todo')
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write('\n'.join(lines or ['noop']) + '\n')
    return path


class RebasePopup(Popup):
    def __init__(self, commits, branch, on_ok):
        self.original, self.commits = commits, list(commits)
        self.branch, self.on_ok = branch, on_ok
        self.sel = self.top = 0
        self.rect = (0, 0, 0, 0)
        self.error = ''

    def key(self, app, k):
        n = len(self.commits)
        c = self.commits[self.sel]
        self.error = ''
        k = RU_TO_QWERTY.get(k, k) if isinstance(k, str) else ''
        if k == 'Esc':
            self.done = True
        elif k in ('Up', 'Down', 'PgUp', 'PgDn', 'Home', 'End'):
            d = {'Up': -1, 'Down': 1, 'PgUp': -10, 'PgDn': 10, 'Home': -n, 'End': n}[k]
            self.sel = max(0, min(n - 1, self.sel + d))
        elif k in ('M-Up', 'M-Down', 'M-S-Up', 'M-S-Down', 'S-Up', 'S-Down', 'K', 'J'):
            to = self.sel + (-1 if k.endswith('Up') or k == 'K' else 1)
            if 0 <= to < n:
                self.commits.insert(to, self.commits.pop(self.sel))
                self.sel = to
        elif k == 'r':
            def ok(vals):
                if not vals[0].strip():
                    return 'Enter a message'
                c.new_subject, c.action = vals[0].strip(), 'reword'
            app.popups.append(InputDialog('Reword %s' % c.sha[:8], [Field('First line of the message:', c.new_subject or c.subject)], ok, width=90,
                                          hint='The rest of the message stays as it is'))
        elif k in ACTIONS:
            c.action = ACTIONS[k]
            self.sel = min(n - 1, self.sel + 1)
        elif k == 'Enter':
            try:
                todo, base = plan(self.original, self.commits)
            except ValueError as e:
                self.error = str(e)
                return True
            self.done = True
            self.on_ok(todo, base)
        return True

    def mouse(self, app, y, x, bstate):
        from . import term
        py, px, h, w = self.rect
        if bstate & term.BUTTON1_PRESSED and py + 2 <= y < py + h - 4:
            self.sel = max(0, min(len(self.commits) - 1, self.top + y - py - 2))
        return True

    def draw(self, app):
        t = app.theme
        w = min(app.W - 4, 110)
        h = min(app.H - 4, len(self.commits) + 7)
        y, x = max(1, (app.H - h) // 2), (app.W - w) // 2
        self.rect = (y, x, h, w)
        draw_box(app, y, x, h, w, 'Interactive Rebase — %s (newest first)' % self.branch)
        rows = h - 6
        self.top = max(0, min(self.top, len(self.commits) - rows))
        self.top = min(self.top, self.sel) if self.sel < self.top else max(self.top, self.sel - rows + 1)
        for i, c in enumerate(self.commits[self.top:self.top + rows]):
            sel = self.top + i == self.sel
            bg = 'popup_sel' if sel else 'popup_bg'
            app.put(y + 2 + i, x + 1, ' ' * (w - 2), t.attr('fg', bg))
            app.put(y + 2 + i, x + 3, pad({'squash': 'squash ↓', 'fixup': 'fixup ↓'}.get(c.action, c.action), 9), t.attr(COLORS[c.action], bg, 'b'))
            app.put(y + 2 + i, x + 13, c.sha[:8], t.attr('dim', bg))
            mark = 'pushed' if c.pushed else ''
            text = c.new_subject if c.action == 'reword' else c.subject
            app.put(y + 2 + i, x + 23, clip(text, w - 33), t.attr('dim' if c.action == 'drop' else 'fg', bg, 's' if c.action == 'drop' else ''))
            app.put(y + 2 + i, x + w - 2 - swidth(mark), mark, t.attr('warning', bg))
        hint = self.error or 'p pick · r reword · s squash into the older commit · f the same without its message · d drop'
        app.put(y + h - 3, x + 3, clip(trm(hint), w - 6), t.attr('red' if self.error else 'dim', 'popup_bg'))
        app.put(y + h - 2, x + 3, clip(trm('Alt+↑/↓ move · Enter start · Esc cancel'), w - 6), t.attr('dim', 'popup_bg'))
        return None


class Rebase(Part):
    """Interactive rebase. An object of its own: app.rebase."""
    def rebase_in_progress(self, g):
        for name in ('rebase-merge', 'rebase-apply'):
            p = g.run(['rev-parse', '--git-path', name])[1].strip()
            if p and os.path.isdir(os.path.join(g.root, p)):
                return True
        return False

    def git_interactive_rebase(self):
        g = self.app.git_ok()
        if not g:
            return
        if self.rebase_in_progress(g):
            self.rebase_stopped(g)
            return
        self.app.save_all(quiet=True)
        if self.app.unsaved():
            return
        commits = recent_commits(g)
        if not commits:
            self.app.status('No commits to rebase (a merge commit is the newest one)' if g.head else 'No commits yet')
            return

        def start(todo, base):
            if any(c.pushed for c in todo):
                self.app.popups.append(ConfirmDialog('Rewrite pushed commits?', 'Some of these commits are on the server already. After this the branch '
                                                 'needs a forced push, and others who pulled it will have to fix their copy.',
                                                 [('Rewrite', lambda: self.run_rebase(g, todo, base)), ('Cancel', None)], default=1, danger=True))
            else:
                self.run_rebase(g, todo, base)
        self.app.popups.append(RebasePopup(commits, g.branch(), start))

    def run_rebase(self, g, todo, base):
        git_dir = os.path.join(g.root, g.run(['rev-parse', '--git-dir'])[1].strip())
        path = write_todo(os.path.join(git_dir, 'tidea-rebase'), todo)
        old = g.run(['rev-parse', '--short', 'HEAD'])[1].strip()
        # git calls the "editor" with its instruction file: ours replaces it
        env = {'GIT_SEQUENCE_EDITOR': 'cp ' + shlex.quote(path.replace(os.sep, '/')), 'GIT_EDITOR': 'true'}
        r = g.run(REBASE + ['-i', '--autostash', '--keep-empty'] + ([base] if base else ['--root']), timeout=300, env=env)
        self.rebase_done(g, r, 'Rebased %d commit%s; the old state is %s' % (len(todo), '' if len(todo) == 1 else 's', old))

    def rebase_done(self, g, result, message):
        rc, out, err = result
        g.refresh_head()
        self.app.check_external_changes()
        self.app.git_refresh()
        if rc != 0:
            lines = [l for l in (err or out).strip().splitlines() if not l.startswith('hint:')]
            self.app.status('Rebase: %s' % (lines[-1] if lines else 'failed'), error=True)
        if self.rebase_in_progress(g):
            self.rebase_stopped(g)
        elif rc != 0:
            return
        elif 'autostash resulted in conflicts' in out + err:
            self.app.status('Rebased, but your uncommitted changes conflict: they are in Git > Unstash Changes…', error=True)
        else:
            self.app.status(message)

    def rebase_stopped(self, g):
        files = [l for l in g.run(['diff', '--name-only', '--diff-filter=U'])[1].splitlines() if l]
        env = {'GIT_EDITOR': 'true'}

        def step(arg, message):
            def fn():
                self.app.save_all(quiet=True)
                if self.app.unsaved():
                    return
                # the IDE keeps writing this file; when it is committed, git refuses to overwrite the untracked copy
                ws = os.path.join(self.app.project.root, '.tidea', 'workspace.json')
                if os.path.exists(ws) and g.run(['ls-files', '--error-unmatch', '--', ws])[0] != 0:
                    os.remove(ws)
                self.rebase_done(g, g.run(REBASE + [arg], timeout=300, env=env), message)
            return fn
        text = 'Conflicts in:\n%s\nResolve them, then open Git > Interactive Rebase… again and continue.' % '\n'.join(files[:8]) if files else \
            'The rebase is stopped. All conflicts are resolved: continue?'
        buttons = [('Resolve Conflicts', self.app.resolve_conflicts)] if files else [('Continue', step('--continue', 'Rebase finished'))]
        self.app.popups.append(ConfirmDialog('Rebase in progress', text, buttons + [
            ('Skip Commit', step('--skip', 'Rebase finished')), ('Abort', step('--abort', 'Rebase aborted; nothing changed')), ('Later', None)]))
