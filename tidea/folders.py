"""Several folders in one window: the first one is the main folder; the others are shown and searched with it, their files are built
and tested in their own folder, and Git works in the repository of the file that is open."""
import os
from contextlib import contextmanager

from .git import Git
from .languages import lang_of
from .moving import inside
from .util import shorten_home
from .widgets import ConfirmDialog, Field, InputDialog


class FoldersMixin:
    def add_folder_dialog(self):
        if not self.project:
            return

        def ok(vals):
            folder = os.path.realpath(os.path.join(self.project.root, os.path.expanduser(vals[0].strip())))
            if not vals[0].strip() or not os.path.isdir(folder):
                return 'No such folder'
            if any(inside(folder, r) or inside(r, folder) for r in self.project.roots()):
                return 'This folder is shown already'
            if os.path.splitdrive(folder)[0] != os.path.splitdrive(self.project.root)[0]:
                return 'The folder must be on the same drive'
            self.set_folders(self.project.folders + [folder])
            self.status('Added %s: it is searched together with the project' % shorten_home(folder))
            return None
        start = shorten_home(os.path.dirname(self.project.root)).rstrip(os.sep) + os.sep
        self.popups.append(InputDialog('Add Folder', [Field('Folder:', start, path=True)], ok, width=72))

    def set_folders(self, folders):
        p = self.project
        p.folders = folders
        p.expanded.update(folders)
        p.invalidate_tree()
        self._sym_time = 0
        self.save_workspace()
        self.tree_nodes = p.tree()
        self.tree_git_next = 0
        self.dirty = True

    def remove_folder(self, folder):
        self.set_folders([f for f in self.project.folders if f != folder])
        self.status('%s is not shown any more; its files stay' % shorten_home(folder))

    def make_main(self, folder, then=None):
        """The same window, but builds, tests and Git work in this folder now."""
        others = [r for r in self.project.roots() if r != folder]
        tabs, here = [b.path for b in self.buffers if b.path], self.buf.path if self.buf else None
        row, col = (self.buf.row, self.buf.col) if self.buf else (0, 0)
        self.open_project(folder)
        if self.project.root != folder:
            return                                  # unsaved files
        self.set_folders(others)
        for path in tabs:
            if os.path.isfile(path):
                self.open_file(path)
        if here and os.path.isfile(here):
            self.open_file(here, row, col)
        self.status('Main folder: %s' % shorten_home(folder))
        if then:
            self.post(then)

    # ================================================================ builds and tests of the other folders
    def folder_of(self, path):
        p = self.project
        return next((f for f in p.folders if path and inside(path, f)), None) if p else None

    def folder_project(self, folder):
        from .project import Project
        cache = self.__dict__.setdefault('folder_projects', {})
        if folder not in cache:
            cache[folder] = Project(folder)
        return cache[folder]

    @contextmanager
    def in_folder(self, folder):
        """For a moment the folder is the project: commands are made for it and run in it."""
        main = self.project
        self.project = self.folder_project(folder)
        self.project.folders = []
        try:
            yield
        finally:
            self.project = main

    def needs_main(self, again):
        """The current file belongs to another folder and can only be run from there: ask. True when again() is called later."""
        path = self.buf.path if self.buf else None
        folder = next((f for f in self.project.folders if path and inside(path, f)), None) if self.project else None
        if not folder:
            return False
        self.popups.append(ConfirmDialog('Main folder', '%s belongs to %s. Java and Kotlin are built and run in the main folder.' % (os.path.basename(path), os.path.basename(folder)),
                                         [('Make It the Main Folder', lambda: self.make_main(folder, again)), ('Cancel', None)]))
        return True

    def action_run(self, debug=False):
        b = self.buf
        if b and b.path and self.project and (lang_of(b.path) in ('java', 'kotlin') or self.container or self.remote()) and \
                self.needs_main(lambda: self.action_run(debug)):
            return None
        return super().action_run(debug)

    def run_tests(self, selector=None, lang=None, debug=False):
        from . import buildsys
        folder = self.folder_of(self.buf.path if self.buf else None)
        if folder and not debug and buildsys.detect_tests(self.folder_project(folder), lang or self.buf.lang) not in (None, 'junit'):
            self._tests_folder = folder
            with self.in_folder(folder):
                return super().run_tests(selector, lang, debug)
        if self.needs_main(lambda: self.run_tests(selector, lang, debug)):
            return None
        self._tests_folder = None
        return super().run_tests(selector, lang, debug)

    def tests_done(self, rc, output, ms, report_paths):
        folder = getattr(self, '_tests_folder', None)
        if folder and self.project and folder in self.project.folders:
            with self.in_folder(folder):                # the results lead to the files of that folder
                return super().tests_done(rc, output, ms, report_paths)
        return super().tests_done(rc, output, ms, report_paths)

    def action_build(self, then=None):
        from . import buildsys
        b = self.buf
        folder = self.folder_of(b.path if b else None)
        if folder and then is None and not (self.debug and self.debug.active):
            if buildsys.detect(folder) or b.lang in ('rust', 'go', 'c', 'cpp', 'javascript', 'typescript'):
                with self.in_folder(folder):
                    return super().action_build(then)
            if self.needs_main(lambda: self.action_build(then)):
                return None
        return super().action_build(then)

    # ================================================================ Git of the folder of the open file
    def git_follow(self):
        """Commits, history, the Git window and the branch are those of the repository of the current file."""
        p = self.project
        g = getattr(self, 'git', None)
        if not p or g is None:
            return
        gits = self.__dict__.setdefault('folder_gits', {})
        if g not in gits.values():
            self.main_git = g                           # made again when the project (re)starts
        main = getattr(self, 'main_git', g)
        folder = self.folder_of(self.buf.path if self.buf else None)
        want = main
        if folder:
            fg = gits.get(folder)
            if fg is None:
                fg = gits[folder] = Git(folder, held=not self.project.trusted)
            if fg.available and fg.root != (main.root if main else None):
                want = fg
        if want is not g:
            self.git = want
            self.vcs_stamp = getattr(self, 'vcs_stamp', 0) + 1
            self.git_branch = self.read_git_branch()
            if self.bottom_visible and self.bottom_tab == 'Git':
                self.git_refresh()
            self.status('Git: the repository of %s' % os.path.basename(want.root or ''))

    # ================================================================ Git of the other folders
    def folder_git(self, path):
        """The Git of a file outside the main folder, as far as it is known already."""
        for folder, g in self.__dict__.get('folder_gits', {}).items():
            if g.available and inside(path, folder):
                return g
        return None

    def folder_colours(self, folders, colours):
        """In a thread: the changes of all folders."""
        gits = self.__dict__.setdefault('folder_gits', {})
        for folder in folders:
            g = gits.get(folder) or Git(folder, held=not self.project.trusted)
            if g.available:
                g.refresh_head()
                colours.update(colours_of(g, folder))
            gits[folder] = g
        return colours

    def context_items(self, n):
        """Right click on a folder of its own."""
        if n.path not in self.project.folders:
            return []
        return [('Make It the Main Folder', '', lambda: self.make_main(n.path)), ('Remove from the Window', '', lambda: self.remove_folder(n.path)), None]

    def add_menus(self, menus):
        for title, items in menus:
            if title == 'File':
                at = next(i for i, it in enumerate(items) if it and it[0] == 'Open Project…')
                items.insert(at + 1, ('Add Folder to the Window…', '', self.add_folder_dialog))


def colours_of(g, folder):
    from .treeview import git_colours
    return git_colours(g.status()[1], folder)
