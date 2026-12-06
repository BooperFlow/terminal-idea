"""Entry point: python3 -m tidea [project-dir-or-file]"""
import argparse
import locale
import os
import sys
import tempfile

from . import __version__


def selftest():
    """Non-interactive health check (used by the AppImage build)."""
    from . import javatools, term  # noqa: F401 - must be importable
    ok = True
    print('Terminal IDEA', __version__)
    print('python  ', sys.version.split()[0], sys.executable)
    jb = javatools.java_bin()
    print('java    ', jb, javatools.java_version())
    if not jb:
        return 1
    h = javatools.Helper()
    try:
        print('helper  ', h.request('PING')[0], 'from', javatools.helper_dir())
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, 'A.java')
            with open(src, 'w') as f:
                f.write('public class A { int x = "s"; }\n')
            rows = h.request('CHECK', '', '', '', src, '')
            errs = [r for r in rows if r[0] == 'D']
            print('analysis', '%d diagnostic(s): %s' % (len(errs), errs[0][6] if errs else '-'))
            ok &= len(errs) == 1
            with open(src, 'w') as f:
                f.write('public class A { public static void main(String[] a) { System.out.println("run-ok"); } }\n')
            out = os.path.join(d, 'out')
            rows = h.request('BUILD', '', out, '', src, '')
            built = any(r[0] == 'OK' and r[1] == 'true' for r in rows)
            import subprocess
            run = subprocess.run([jb, '-cp', out, 'A'], capture_output=True, text=True, timeout=60).stdout.strip()
            print('build   ', 'ok' if built else 'FAILED', '/ run:', run)
            ok &= built and run == 'run-ok'
        n = sum(1 for r in h.request('CLASSES', '') if r[0] == 'C')
        print('jdk index', n, 'classes')
        ok &= n > 1000
    except Exception as e:  # noqa: BLE001
        print('ERROR   ', e)
        ok = False
    finally:
        h.close()
    print('SELFTEST', 'PASSED' if ok else 'FAILED')
    return 0 if ok else 1


def main():
    if len(sys.argv) > 2 and sys.argv[1] == '--winspell':          # the spell checker of Windows, in a process of its own
        from . import winspell_helper
        return winspell_helper.main(sys.argv[2:])
    if os.name == 'nt' and not sys.flags.utf8_mode and not getattr(sys, 'frozen', False):
        # Windows: files and child processes must use UTF-8 (Cyrillic sources, javac/gcc output)
        import subprocess
        return subprocess.call([sys.executable, '-X', 'utf8', '-m', 'tidea'] + sys.argv[1:])
    from .osdep import refresh_path
    refresh_path()
    cargo_bin = os.path.join(os.path.expanduser('~'), '.cargo', 'bin')     # rustup toolchains (cargo, rust-analyzer)
    if os.path.isdir(cargo_bin) and cargo_bin not in os.environ.get('PATH', '').split(os.pathsep):
        os.environ['PATH'] = os.environ.get('PATH', '') + os.pathsep + cargo_bin
    parser = argparse.ArgumentParser(prog='tidea', description='Terminal IDEA - Java IDE for the terminal')
    parser.add_argument('path', nargs='?', help='project directory or a .java file (default: welcome screen)')
    parser.add_argument('--version', action='version', version='Terminal IDEA %s' % __version__)
    parser.add_argument('--selftest', action='store_true', help='check Python, curses, Java and the compiler helper, then exit')
    parser.add_argument('--install-languages', metavar='LIST', help='install compilers and runtimes, e.g. java,python,cpp,asm,rust,go,javascript,kotlin')
    parser.add_argument('--force', action='store_true', help=argparse.SUPPRESS)      # install even what is there (tests)
    parser.add_argument('--wait', action='store_true', help=argparse.SUPPRESS)       # keep the window open after an error (setup)
    parser.add_argument('--no-session', action='store_true', help='over SSH too, end with the terminal (no session that survives a dropped connection)')
    parser.add_argument('--session', action='store_true', help='run in a session that survives a closed terminal, also without SSH')
    parser.add_argument('--sessions', action='store_true', help='list the sessions that run in the background')
    parser.add_argument('--join', nargs='?', const='', metavar='SESSION', help='watch a session of yours, or one shared with you (Ctrl+] leaves)')
    parser.add_argument('--session-serve', nargs=4, help=argparse.SUPPRESS)
    parser.add_argument('--view', nargs=2, metavar=('ADDRESS', 'KEY'), help=argparse.SUPPRESS)      # a tool window in a window of its own
    args, rest = parser.parse_known_args()
    if args.session_serve:
        from .session import serve_main
        return serve_main(*args.session_serve, ide_args=[a for a in [args.path] + rest if a])
    if rest:
        parser.error('unrecognized arguments: %s' % ' '.join(rest))
    if args.view:
        from .views import view_main
        return view_main(*args.view)
    if args.sessions:
        from .session import list_sessions
        return list_sessions()
    if args.join is not None:
        from .session import join
        return join(args.join)
    if args.install_languages:
        from .toolchains import main as install_languages
        return install_languages(args.install_languages, args.force, args.wait)
    if args.selftest:
        return selftest()
    path = args.path
    if path and not os.path.exists(os.path.expanduser(path)):
        if path.endswith('.java'):
            os.makedirs(os.path.dirname(os.path.abspath(path)) or '.', exist_ok=True)
            open(path, 'w').close()
        else:
            print('tidea: no such file or directory: %s' % path, file=sys.stderr)
            return 2
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print('tidea: must be run in an interactive terminal', file=sys.stderr)
        return 2
    from . import session
    if session.wanted(args):
        try:
            done = session.run(path, [path] if path else [])
        except OSError as e:
            print('tidea: no session (%s); the IDE ends with this terminal' % e, file=sys.stderr)
            done = None
        if done is not None:
            return done
    if os.name != 'nt':
        try:
            locale.setlocale(locale.LC_ALL, '')
        except locale.Error:
            pass
        if 'utf' not in (locale.getlocale(locale.LC_CTYPE)[1] or locale.getpreferredencoding(False)).lower().replace('-', ''):
            for loc in ('C.UTF-8', 'C.utf8', 'en_US.UTF-8', 'ru_RU.UTF-8'):
                try:
                    locale.setlocale(locale.LC_ALL, loc)
                    os.environ['LC_ALL'] = loc   # child processes (javac, java, shell) also get UTF-8
                    break
                except locale.Error:
                    continue
    from .app import App
    from .term import Terminal
    term = Terminal()
    holder = []
    term.start()
    try:
        app = App(term, path)
        holder.append(app)
        app.run()
    finally:
        term.stop()
    app = holder[0] if holder else None
    if app is not None and app.restart and os.name == 'nt':
        from .updater import run_pending_installer
        run_pending_installer(app.project.root if app.project else None)
        return 0
    if app is not None and app.restart:
        from .updater import appimage_path
        image = appimage_path()
        if image:
            argv = [image] + ([app.project.root] if app.project else [])
            os.environ['TIDEA_SPAWNED'] = '1'
            os.execv(image, argv)
    return 0


if __name__ == '__main__':
    sys.exit(main())
