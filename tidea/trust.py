"""Projects of other people: what they would start by themselves waits until the user trusts them."""
import glob
import os

from . import languages
from .project import CONFIG_HOME, load_json, save_json
from .util import shorten_home
from .widgets import ConfirmDialog
from .hooks import Part

FILE = os.path.join(CONFIG_HOME, 'trusted.json')
# build tools and language servers run code from these as soon as they read the project
JVM_FILES = ('pom.xml', 'build.gradle', 'build.gradle.kts', 'settings.gradle', 'settings.gradle.kts')
HELD = ('python', 'jdk', 'cflags', 'container', 'remote')             # settings that name programs


def is_trusted(project):
    """True or False as the user chose, or None when nobody was asked: a project opened before without anything to ask
    about (or before there was this question) is asked when something that runs programs appears in it."""
    known = load_json(FILE, {}).get(project.root)
    return known if isinstance(known, bool) else None           # "false" in quotes is no yes


def set_trust(root, value):
    save_json(FILE, dict(load_json(FILE, {}), **{os.path.realpath(root): value}))


def starts_by_itself(project):
    """Files and settings of the project that run programs without being asked."""
    patterns = ('lombok*.jar', 'lib*/lombok*.jar',
                # AI assistants run the hooks and MCP servers that these name
                '.claude/settings.json', '.claude/settings.local.json', '.mcp.json', 'opencode.json', 'opencode.jsonc', '.opencode',
                '.gemini/settings.json',
                # Maven and Gradle run the build files (and the wrappers) of the project when the classpath is read
                'mvnw', 'mvnw.cmd', 'gradlew', 'gradlew.bat') + JVM_FILES
    if languages.cargo():
        patterns += ('Cargo.toml', '*/Cargo.toml')
    found = [os.path.relpath(f, project.root) for p in patterns for f in glob.glob(os.path.join(glob.escape(project.root), p))]
    if git_repository(project.root):
        found.append('.git (its configuration can name programs that Git runs)')
    return found + ['.tidea/project.json: ' + k for k in HELD if project.config.get(k)]


def git_repository(root):
    """True when the folder or one above it is a Git repository (a .git folder, or a .git file of a worktree)."""
    d = os.path.realpath(root)
    while True:
        if os.path.exists(os.path.join(d, '.git')):
            return True
        up = os.path.dirname(d)
        if up == d:
            return False
        d = up


class Trust(Part):
    """Trusted projects. An object of its own: app.trust."""
    def check_trust(self):
        """Called for a project that is being opened, before anything of it is used."""
        p = self.app.project
        trusted = is_trusted(p)
        if trusted:
            return
        if trusted is None and not starts_by_itself(p):
            return                              # asked when there is something to ask about
        if starts_by_itself(p):
            p.restrict(HELD)
            set_trust(p.root, False)
            self.app.post(lambda: p is self.app.project and (self.trust_dialog() if trusted is None else self.app.status('Only view: File > Trust This Project… turns everything on')))

    def trust_dialog(self):
        p = self.app.project
        if not p or p.trusted:
            self.app.status('This project is trusted')
            return

        def yes():
            set_trust(p.root, True)
            self.app.open_project(p.root)
        found = starts_by_itself(p)
        self.app.popups.append(ConfirmDialog('Do you trust this project?', '%s\n\nThe IDE reads it with build tools, language servers, Git and AI assistants, and they can run code from it:\n%s\n\nWithout trust you can read and edit the files.' %
                                         (shorten_home(p.root), ', '.join(found[:4]) or ', '.join(p.held)), [('Trust', yes), ('Only View', None)], default=1))

    def add_menus(self, menus):
        if self.app.project and not self.app.project.trusted:
            items = menus[0][1]
            at = next(i for i, it in enumerate(items) if it and it[0].startswith('Open Project'))
            items.insert(at + 1, ('Trust This Project…', '', self.trust_dialog))
