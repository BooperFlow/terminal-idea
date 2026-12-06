"""Platform differences (Linux/macOS vs Windows): processes, paths, executables, clipboard, file dialogs."""
import glob
import os
import shutil
import signal
import subprocess
import sys

WINDOWS = os.name == 'nt'


def _which_not_here(cmd, mode=os.F_OK | os.X_OK, path=None):
    """shutil.which of Python 3.11 and older on Windows, without the current folder (where a project may be): only PATH."""
    if os.path.dirname(cmd):
        return _which(cmd, mode, path)
    exts = [e for e in os.environ.get('PATHEXT', '.COM;.EXE;.BAT;.CMD').split(';') if e]
    names = [cmd] if any(cmd.lower().endswith(e.lower()) for e in exts) else [cmd + e for e in exts] + [cmd]
    for d in (path if path is not None else os.environ.get('PATH', '')).split(os.pathsep):
        d = d.strip('"')
        if not d or d == os.curdir:
            continue
        for n in names:
            f = os.path.join(d, n)
            if os.path.isfile(f) and os.access(f, mode):
                return f
    return None


if WINDOWS:
    # Windows looks for a program in the current folder first; started in a project, a python3.bat or git.cmd of the project
    # would run instead of the real one. This turns that off for Windows itself (CreateProcess) and for shutil.which.
    os.environ['NoDefaultCurrentDirectoryInExePath'] = '1'
    if sys.version_info < (3, 12):                      # newer ones honour the variable themselves
        _which = shutil.which
        shutil.which = _which_not_here
EXE = '.exe' if WINDOWS else ''


def popen_group_kwargs():
    """Start a child in its own process group so it can be stopped with its children."""
    if WINDOWS:
        return {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP}
    return {'start_new_session': True}


def kill_tree(proc, force=False):
    if proc is None or proc.poll() is not None:
        return
    if WINDOWS:
        try:
            subprocess.run(['taskkill', '/T', '/F' if force else '/F', '/PID', str(proc.pid)],
                           capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)
    except OSError:
        try:
            proc.kill() if force else proc.terminate()
        except OSError:
            pass


def config_home():
    if WINDOWS:
        return os.path.join(os.environ.get('APPDATA') or os.path.expanduser('~'), 'terminal-idea')
    return os.path.join(os.environ.get('XDG_CONFIG_HOME', os.path.expanduser('~/.config')), 'terminal-idea')


def cache_home():
    if WINDOWS:
        return os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'terminal-idea', 'cache')
    return os.path.join(os.environ.get('XDG_CACHE_HOME', os.path.expanduser('~/.cache')), 'terminal-idea')


def bin_path(home, name):
    """<home>/bin/<name>[.exe]"""
    return os.path.join(home, 'bin', name + EXE)


def jdk_search_globs():
    if WINDOWS:
        pf = [os.environ.get(v) for v in ('ProgramFiles', 'ProgramW6432', 'ProgramFiles(x86)') if os.environ.get(v)]
        globs = []
        for base in pf:
            for vendor in ('Java', 'Eclipse Adoptium', 'Microsoft', 'Zulu', 'Amazon Corretto', 'BellSoft', 'OpenJDK',
                           'Semeru', 'RedHat'):
                globs.append(os.path.join(base, vendor, '*'))
        return globs + [os.path.join(os.path.expanduser('~'), '.jdks', '*')]
    return ['~/.jdks/*', '/usr/lib/jvm/*', '/usr/java/*', '/opt/java/*', '/opt/jdk*', '/opt/*jdk*',
            '~/.sdkman/candidates/java/*', '~/.local/share/jdks/*', '/usr/local/lib/jvm/*',
            '/Library/Java/JavaVirtualMachines/*/Contents/Home',            # macOS installers
            '/opt/homebrew/opt/openjdk*/libexec/openjdk.jdk/Contents/Home',  # Homebrew (Apple silicon)
            '/usr/local/opt/openjdk*/libexec/openjdk.jdk/Contents/Home',     # Homebrew (Intel)
            '~/Library/Java/JavaVirtualMachines/*/Contents/Home']


def python_candidates():
    return ('python3', 'python', 'py') if WINDOWS else ('python3', 'python')


def shell_command():
    if WINDOWS:
        return [shutil.which('pwsh') or shutil.which('powershell') or os.environ.get('COMSPEC', 'cmd.exe'), '-NoLogo'] \
            if (shutil.which('pwsh') or shutil.which('powershell')) else [os.environ.get('COMSPEC', 'cmd.exe')]
    shell = os.environ.get('SHELL') or '/bin/bash'
    return [shell if os.path.exists(shell) else '/bin/sh', '-i']


def refresh_path():
    """Windows: add the folders that installers put into PATH after this process (or its terminal) was started."""
    if not WINDOWS:
        return
    import winreg
    have = os.environ.get('PATH', '').split(os.pathsep)
    known = {os.path.normcase(p.rstrip('\\/')) for p in have}
    for root, key in ((winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'),
                      (winreg.HKEY_CURRENT_USER, 'Environment')):
        try:
            with winreg.OpenKey(root, key) as k:
                value = os.path.expandvars(winreg.QueryValueEx(k, 'Path')[0])
        except OSError:
            continue
        for p in value.split(os.pathsep):
            n = os.path.normcase(p.strip().rstrip('\\/'))
            if n and n not in known:
                known.add(n)
                have.append(p.strip())
    # gcc, gdb and nasm installed with winget are not always put into PATH
    for p in glob.glob(os.path.join(os.environ.get('LOCALAPPDATA') or '', 'Microsoft', 'WinGet', 'Packages', 'BrechtSanders.WinLibs*', 'mingw*', 'bin')):
        if os.path.normcase(p) not in known:
            have.append(p)
    os.environ['PATH'] = os.pathsep.join(have)


# ------------------------------------------------------------------ clipboard (Windows)
def win_clipboard_set(text):
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.restype = ctypes.c_void_p
    data = (text.replace('\n', '\r\n') + '\0').encode('utf-16-le')
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(0x0042, len(data))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(13, h)          # CF_UNICODETEXT
        return True
    finally:
        user32.CloseClipboard()


def win_clipboard_get():
    import ctypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_wchar_p
    if not user32.OpenClipboard(None):
        return None
    try:
        h = user32.GetClipboardData(13)
        if not h:
            return None
        text = kernel32.GlobalLock(ctypes.c_void_p(h))
        kernel32.GlobalUnlock(ctypes.c_void_p(h))
        return (text or '').replace('\r\n', '\n')
    finally:
        user32.CloseClipboard()


# ------------------------------------------------------------------ file dialogs (Windows)
def win_pick(kind, start, title):
    """Native folder/file dialog through PowerShell (WinForms). Returns a path or ''."""
    ps = shutil.which('powershell') or shutil.which('pwsh')
    if not ps:
        return ''
    start = (start or os.path.expanduser('~')).replace("'", "''")
    title = title.replace("'", "''")
    if kind == 'dir':
        script = ("Add-Type -AssemblyName System.Windows.Forms; $d = New-Object System.Windows.Forms.FolderBrowserDialog; "
                  "$d.Description = '%s'; $d.SelectedPath = '%s'; $d.ShowNewFolderButton = $true; "
                  "if ($d.ShowDialog() -eq 'OK') { [Console]::OutputEncoding = [Text.Encoding]::UTF8; $d.SelectedPath }") % (title, start)
    else:
        script = ("Add-Type -AssemblyName System.Windows.Forms; $d = New-Object System.Windows.Forms.OpenFileDialog; "
                  "$d.Title = '%s'; $d.InitialDirectory = '%s'; "
                  "$d.Filter = 'Source files|*.java;*.c;*.cpp;*.h;*.hpp;*.py|All files|*.*'; "
                  "if ($d.ShowDialog() -eq 'OK') { [Console]::OutputEncoding = [Text.Encoding]::UTF8; $d.FileName }") % (title, start)
    try:
        r = subprocess.run([ps, '-NoProfile', '-STA', '-Command', script], capture_output=True, timeout=600)
        return r.stdout.decode('utf-8', 'replace').strip()
    except (OSError, subprocess.TimeoutExpired):
        return ''


def frozen():
    """Running as a packaged executable (PyInstaller on Windows)."""
    return bool(getattr(sys, 'frozen', False))
