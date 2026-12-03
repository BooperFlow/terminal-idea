"""Install compilers and runtimes: tidea --install-languages java,python,go (the Windows setup program runs this for the
languages chosen there). Uses winget, apt or Homebrew; the Kotlin compiler comes from its GitHub release."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile

from . import asm, languages, langx
from .i18n import lang

KOTLIN_API = 'https://api.github.com/repos/JetBrains/kotlin/releases/latest'
# key: (name, winget package, extra winget arguments, page for a manual download)
LANGUAGES = {
    'java': ('Java (JDK 25)', 'EclipseAdoptium.Temurin.25.JDK', [], 'https://adoptium.net'),
    'kotlin': ('Kotlin', None, [], 'https://kotlinlang.org/docs/command-line.html'),
    'python': ('Python', 'Python.Python.3.13', [], 'https://www.python.org/downloads'),
    'cpp': ('C / C++ (GCC, gdb)', 'BrechtSanders.WinLibs.POSIX.UCRT', [], 'https://winlibs.com'),
    'asm': ('Assembly (NASM)', 'BrechtSanders.WinLibs.POSIX.UCRT', [], 'https://winlibs.com'),          # the same package has nasm
    # the GNU toolchain brings its own linker; the default one needs Visual Studio
    'rust': ('Rust', 'Rustlang.Rustup', ['--override', '-y --default-host x86_64-pc-windows-gnu'], 'https://rustup.rs'),
    'go': ('Go', 'GoLang.Go', [], 'https://go.dev/dl'),
    'javascript': ('JavaScript / TypeScript (Node.js)', 'OpenJS.NodeJS.LTS', [], 'https://nodejs.org'),
}
ALIASES = {'c': 'cpp', 'nasm': 'asm', 'assembly': 'asm', 'assembler': 'asm', 'c++': 'cpp', 'typescript': 'javascript', 'node': 'javascript', 'js': 'javascript', 'ts': 'javascript'}
# winget: nothing newer to install / already installed
ALREADY = {0x8A15002B, 0x8A150061}


def say(en, ru):
    print(ru if lang() == 'ru' else en, flush=True)


def has_jdk():
    from .javatools import find_jdks
    return any(j['compiler'] for j in find_jdks())


def installed(key):
    """Can the IDE use this language already?"""
    found = {'java': has_jdk, 'kotlin': languages.kotlinc_exe, 'python': languages.python_exe, 'cpp': lambda: languages.compiler('cpp'),
             'asm': lambda: asm.nasm_exe() and languages.compiler('c'),
             'rust': languages.rustc, 'go': languages.go_exe, 'javascript': lambda: langx.ts_runner(languages.node_exe())}[key]
    return bool(found())


def parse(text):
    """'java, C++' -> ['java', 'cpp']; ValueError for an unknown name. Kotlin needs a JDK."""
    keys = []
    for name in text.lower().replace(' ', '').split(','):
        key = ALIASES.get(name, name)
        if not key or key in keys:
            continue
        if key not in LANGUAGES:
            raise ValueError(name)
        keys.append(key)
    if 'kotlin' in keys and 'java' not in keys:
        keys.insert(0, 'java')
    return keys


def winget(package, extra):
    exe = shutil.which('winget')
    if not exe:
        say('winget is not available: install "App Installer" from the Microsoft Store.',
            'Не найден winget: установите «Установщик приложений» из Microsoft Store.')
        return False
    rc = subprocess.call([exe, 'install', '--id', package, '--exact', '--source', 'winget', '--silent', '--disable-interactivity',
                          '--accept-package-agreements', '--accept-source-agreements'] + extra)
    return rc == 0 or rc & 0xFFFFFFFF in ALREADY


def system_install(key):
    """Linux and macOS: run the command the IDE suggests for the language."""
    hint = languages.INSTALL['typescript' if key == 'javascript' else key].split()       # typescript brings node too
    if hint[:3] == ['sudo', 'apt', 'install'] and shutil.which('apt-get'):
        cmd = (['sudo'] if os.getuid() else []) + ['apt-get', 'install', '-y'] + hint[3:]
    elif hint[0] in ('brew', 'xcode-select') and shutil.which(hint[0]):
        cmd = hint
    else:
        return False
    print('$ ' + ' '.join(cmd), flush=True)
    return subprocess.call(cmd) == 0


def install_kotlin(folder=None):
    """Download the compiler, verify its SHA-256 and unpack it where languages.kotlinc_exe looks."""
    folder = folder or languages.KOTLIN_HOME
    req = {'User-Agent': 'terminal-idea'}
    with urllib.request.urlopen(urllib.request.Request(KOTLIN_API, headers=req), timeout=60) as r:
        assets = json.load(r)['assets']
    asset = next(a for a in assets if a['name'].startswith('kotlin-compiler-') and a['name'].endswith('.zip') and 'native' not in a['name'])
    kind, _, want = (asset.get('digest') or '').partition(':')
    if kind != 'sha256' or not want:
        raise OSError('the release has no checksum')
    parent = os.path.dirname(folder)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix='kotlinc-', dir=parent)
    try:
        path, digest = os.path.join(tmp, 'kotlin.zip'), hashlib.sha256()
        with urllib.request.urlopen(urllib.request.Request(asset['browser_download_url'], headers=req), timeout=60) as r, open(path, 'wb') as f:
            for block in iter(lambda: r.read(1 << 18), b''):
                digest.update(block)
                before = f.tell() * 10 // asset['size']
                f.write(block)
                if f.tell() * 10 // asset['size'] > before:
                    print('  %d / %d MB' % (f.tell() >> 20, asset['size'] >> 20), flush=True)
        if digest.hexdigest() != want:
            raise OSError('checksum mismatch')
        with zipfile.ZipFile(path) as z:
            z.extractall(tmp)
        for name in os.listdir(os.path.join(tmp, 'kotlinc', 'bin')):          # zip files do not keep the execute permission
            os.chmod(os.path.join(tmp, 'kotlinc', 'bin', name), 0o755)
        shutil.rmtree(folder, ignore_errors=True)
        os.replace(os.path.join(tmp, 'kotlinc'), folder)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return True


def install(keys, force=False, wait=False):
    """Install the languages one after another; returns the number that failed."""
    from .osdep import refresh_path
    failed = []
    for i, key in enumerate(keys):
        name, package, extra, page = LANGUAGES[key]
        print('\n[%d/%d] %s' % (i + 1, len(keys), name), flush=True)
        if installed(key) and not force:
            say('Already installed.', 'Уже установлено.')
            continue
        try:
            ok = install_kotlin() if key == 'kotlin' else winget(package, extra) if os.name == 'nt' else system_install(key)
        except (OSError, ValueError, KeyError, StopIteration, zipfile.BadZipFile) as e:
            print(e)
            ok = False
        refresh_path()
        if not ok or not installed(key):             # a finished installer is not enough: the IDE has to find the tools
            failed.append((name, page))
    print()
    if failed:
        say('Not installed (you can download them yourself):', 'Не установлено (можно скачать вручную):')
        for name, page in failed:
            print('  %s — %s' % (name, page))
        if wait:
            say('Press Enter to continue…', 'Нажмите Enter, чтобы продолжить…')
            try:
                input()
            except EOFError:
                pass
    else:
        say('All languages are ready.', 'Все языки готовы.')
    return len(failed)


def main(text, force=False, wait=False):
    try:
        keys = parse(text)
    except ValueError as e:
        print('Unknown language: %s. Known: %s' % (e, ', '.join(LANGUAGES)))
        return 2
    return 1 if install(keys, force, wait) else 0
