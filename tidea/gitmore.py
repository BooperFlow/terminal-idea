"""Git worktrees (several branches checked out at once) and bisect (which commit has brought the mistake)."""
import os
import re

from .util import shorten_home
from .widgets import ConfirmDialog, Field, InputDialog, ListItem, ListPopup, TextViewer
from .hooks import Part
from .git import SAFE


def worktrees(g):
    """[(folder, branch or commit)], the main one first."""
    res = []
    for block in g.run(['worktree', 'list', '--porcelain'])[1].strip().split('\n\n'):
        f = dict(line.partition(' ')[::2] for line in block.splitlines())
        if f.get('worktree') and 'prunable' not in f:
            res.append((os.path.realpath(f['worktree']), f['branch'].replace('refs/heads/', '', 1) if f.get('branch') else f.get('HEAD', '')[:8]))
    return res


class GitTools(Part):
    """Worktrees and bisect. An object of its own: app.gitmore."""
    def open_worktree(self, path):
        """A worktree is the repository of this project: trusted as much as this project is."""
        if self.app.project and self.app.project.trusted:
            from .trust import set_trust
            set_trust(path, True)
        self.app.open_project(path)

    def git_worktrees(self):
        g = self.app.git_ok()
        if not g:
            return
        found = worktrees(g)
        items = [ListItem('+ New Worktree…', 'another branch in its own folder', None, 'action')]
        items += [ListItem(branch, shorten_home(path), (path, branch, i == 0), 'run' if path == g.root else 'folder') for i, (path, branch) in enumerate(found)]

        def pick(it):
            if it.value is None:
                self.new_worktree(g)
                return
            path, branch, main = it.value
            acts = [ListItem('Open as Project', '', 'open', 'run')] if path != g.root else []
            if not main and path != g.root:
                acts.append(ListItem('Remove the Folder', 'the branch stays', 'remove', 'error'))
            if not acts:
                self.app.status('This folder is open already')
                return
            self.app.popups.append(ListPopup(branch, acts, lambda a: self.open_worktree(path) if a.value == 'open' else self.remove_worktree(g, path), filterable=False, width=60))
        self.app.popups.append(ListPopup('Worktrees', items, pick, width=90))

    def new_worktree(self, g):
        base = os.path.dirname(g.root) if os.path.basename(g.root) else g.root

        def ok(vals):
            branch, folder = vals[0].strip(), os.path.expanduser(vals[1].strip())
            if not branch:
                return 'Type the name of a branch'
            path = os.path.join(base, folder or '%s-%s' % (os.path.basename(g.root), re.sub(r'[^\w.-]+', '-', branch)))
            known = g.run(['rev-parse', '--verify', '--quiet', 'refs/heads/' + branch])[0] == 0 or \
                any(b.partition('/')[2] == branch for _, b in g.branches())                    # of a server: git makes the local one
            rc, out, err = g.run(['worktree', 'add'] + ([path, branch] if known else ['-b', branch, path]), timeout=300)
            if rc != 0:
                return (err or out).strip().splitlines()[-1][-200:]
            self.app.popups.append(ConfirmDialog('Worktree', 'The branch %s is in %s' % (branch, shorten_home(path)), [('Open It', lambda: self.open_worktree(path)), ('Stay Here', None)]))
            return None
        self.app.popups.append(InputDialog('New Worktree', [Field('Branch (a new name makes a new branch):', ''), Field('Folder (empty = next to this project):', '', path=True)], ok, width=72))

    def remove_worktree(self, g, path):
        def remove(force):
            rc, out, err = g.run(['worktree', 'remove'] + (['--force'] if force else []) + [path], timeout=120)
            if rc == 0:
                self.app.status('Removed %s' % shorten_home(path))
            elif not force and ('modified' in err or 'untracked' in err):
                self.app.popups.append(ConfirmDialog('Worktree', 'There are files in %s that are not committed. They will be lost.' % shorten_home(path),
                                                 [('Delete Them', lambda: remove(True)), ('Cancel', None)], default=1, danger=True))
            else:
                self.app.status((err or out).strip()[-200:], error=True)
        remove(False)

    # ================================================================ bisect
    def bisecting(self, g):
        p = g.run(['rev-parse', '--git-path', 'BISECT_LOG'])[1].strip()
        return bool(p) and os.path.exists(os.path.join(g.root, p))

    def git_bisect(self):
        g = self.app.git_ok()
        if not g:
            return
        if self.bisecting(g):
            self.bisect_question(g)
            return
        self.app.save_all(quiet=True)
        if self.app.unsaved():
            return
        if g.run(['status', '--porcelain', '--untracked-files=no'])[1].strip():
            self.app.status('Commit or stash your changes first: old versions of the files are needed', error=True)
            return
        log = g.run(['log', '--date=short', '--format=%h  %ad  %s', '-n', '300'])[1].splitlines()[1:]
        if not log:
            self.app.status('There are no older commits')
            return

        def picked(it):
            def ok(vals):
                rc, out, err = g.run(['bisect', 'start', 'HEAD', it.value], timeout=120)
                if rc != 0:
                    g.run(['bisect', 'reset'])
                    return (err or out).strip().splitlines()[-1][-200:]
                if vals[0].strip():
                    self.bisect_run(g, vals[0].strip())
                else:
                    self.bisect_done(g, (rc, out, err))
                return None
            self.app.popups.append(InputDialog('Find the Commit with the Mistake', [Field('Command that fails when the mistake is there (empty = you try it yourself):', '')], ok, width=84))
        self.app.popups.append(ListPopup('Which commit still worked?', [ListItem(x, '', x.split()[0], None) for x in log], picked, width=min(120, self.app.W - 4)))

    def bisect_run(self, g, command):
        self.app.build_tool_view = True
        self.app.show_bottom('Build', focus=False)
        self.app.status('Looking for the commit…')
        self.app.stream_commands('git bisect run', [[g.exe] + SAFE + ['bisect', 'run', 'sh', '-c', command]], g.root, lambda rc, out, ms: self.bisect_done(g, (rc, out, out)), here=True)

    def bisect_done(self, g, result):
        """After every step: the next question, or the answer."""
        rc, out, err = result
        g.refresh_head()
        self.app.check_external_changes()
        self.app.git_refresh()
        m = re.search(r'^([0-9a-f]{40}) is the first \'?(?:bad|new)\'? commit', out, re.M)              # newer Git has quotes
        if m:
            sha = m.group(1)
            about = g.run(['log', '-1', '--date=short', '--format=%h  %an, %ad%n%s', sha])[1].strip()
            self.app.popups.append(ConfirmDialog('The mistake came with this commit', about, [('Show It', lambda: self.bisect_show(g, sha)), ('Back to My Branch', lambda: self.bisect_reset(g))]))
        elif 'commit could be any of' in out + err:
            self.app.status('Only skipped commits are left: the mistake came with one of them', error=True)
        elif rc != 0:
            self.app.status('Bisect: %s' % ((err or out).strip().splitlines() or ['failed'])[-1][-200:], error=True)
        else:
            self.bisect_question(g, out)

    def bisect_show(self, g, sha):
        self.bisect_reset(g)
        self.app.popups.append(TextViewer('Commit %s' % sha[:8], g.run(['show', '--stat', '-p', '--format=fuller', sha])[1].split('\n'), width=120))

    def bisect_reset(self, g):
        self.app.save_all(quiet=True)
        rc, out, err = g.run(['bisect', 'reset'], timeout=120)
        g.refresh_head()
        self.app.check_external_changes()
        self.app.git_refresh()
        self.app.status('You are on %s again' % g.branch() if rc == 0 else (err or out).strip()[-200:], error=rc != 0)

    def bisect_question(self, g, out=''):
        now = g.run(['log', '-1', '--date=short', '--format=%h  %ad  %s'])[1].strip()
        m = re.search(r'(\d+) revisions? left', out)
        left = '\nCommits left to look at: %s' % m.group(1) if m else ''

        def step(answer):
            def fn():
                self.app.save_all(quiet=True)
                self.bisect_done(g, g.run(['bisect', answer], timeout=120))
            return fn
        self.app.popups.append(ConfirmDialog('Find the Commit with the Mistake', 'The files are now as in this commit:\n%s%s\nIs the mistake there? Later: try it, then open this menu item again.' % (now, left),
                                         [('It Works', step('good')), ('Mistake', step('bad')), ('Cannot Tell', step('skip')), ('Later', None), ('Stop', lambda: self.bisect_reset(g))], default=3))

    def add_menus(self, menus):
        for title, items in menus:
            if title == 'Git':
                at = next(i for i, it in enumerate(items) if it and it[0] == 'Interactive Rebase…')
                items[at + 1:at + 1] = [('Find the Commit with the Mistake (Bisect)…', '', self.git_bisect), ('Worktrees…', '', self.git_worktrees)]
