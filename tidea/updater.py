"""Self-update from GitHub Releases (for the AppImage build).

The latest release is checked at most once a day (or on demand). A newer AppImage is downloaded next to
the running one, verified against the published .sha256 file and then atomically replaces it; the new
version starts on the next launch (or immediately via "Restart").
"""
import hashlib
import json
import os
import platform
import re
import sys
import time
import urllib.request

from . import __version__
from .project import CONFIG_HOME, load_json_often, save_json

pending_installer = None      # Windows: downloaded setup.exe to run after the IDE exits


def run_pending_installer(project_dir=None):
    """Windows: run the downloaded installer silently once the IDE has exited, then start the new version."""
    if not pending_installer or not os.path.exists(pending_installer):
        return False
    import subprocess
    import tempfile
    exe = sys.executable
    script = os.path.join(tempfile.gettempdir(), 'terminal-idea-update.cmd')
    with open(script, 'w', encoding='utf-8') as f:
        f.write('@echo off\r\nchcp 65001 >nul\r\necho Updating Terminal IDEA...\r\ntimeout /t 2 /nobreak >nul\r\n'
                '"%s" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS\r\nstart "" "%s" %s\r\n' % (
                    pending_installer, exe, ('"%s"' % project_dir) if project_dir else ''))
    subprocess.Popen(['cmd', '/c', script], creationflags=subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS)
    return True


REPO = os.environ.get('TIDEA_UPDATE_REPO', 'BooperFlow/terminal-idea')
API_LATEST = os.environ.get('TIDEA_UPDATE_API', 'https://api.github.com/repos/%s/releases/latest')
SETTINGS_FILE = os.path.join(CONFIG_HOME, 'settings.json')
CHECK_INTERVAL = 24 * 3600
MODES = ('ask', 'auto', 'off')   # ask before installing / install silently / never check automatically
USER_AGENT = 'terminal-idea-updater/%s' % __version__


def settings():
    st = load_json_often(SETTINGS_FILE, {})
    if st.get('update_mode') not in MODES:
        st['update_mode'] = 'ask'
    st.setdefault('last_update_check', 0)
    st.setdefault('skip_version', '')
    return st


def save_settings(st):
    save_json(SETTINGS_FILE, st)


def parse_version(s):
    nums = [int(x) for x in re.findall(r'\d+', s or '')[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def is_newer(tag, current=__version__):
    return parse_version(tag) > parse_version(current)


def installed_by_apt():
    """True when this copy comes from the terminal-idea Debian package (updates arrive via apt)."""
    return os.path.realpath(__file__).startswith('/usr/share/terminal-idea/')


APT_UPGRADE = 'sudo apt update && sudo apt install --only-upgrade terminal-idea'


def appimage_path():
    """Path of the running .AppImage file, or None when running from source."""
    p = os.environ.get('APPIMAGE')
    return p if p and os.path.isfile(p) else None


def _get(url, timeout):
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept': 'application/vnd.github+json'})
    return urllib.request.urlopen(req, timeout=timeout)


def fetch_latest(timeout=10):
    with _get(API_LATEST.replace('%s', REPO), timeout) as r:
        data = json.loads(r.read().decode('utf-8'))
    assets = {a['name']: a['browser_download_url'] for a in data.get('assets', [])}
    if os.name == 'nt':
        image = next((n for n in assets if n.startswith('TerminalIDEA-Setup') and n.endswith('.exe')), None)
    else:
        import platform
        arch = {'arm64': 'aarch64', 'amd64': 'x86_64'}.get(platform.machine().lower(), platform.machine().lower())
        image = next((n for n in assets if n.endswith('.AppImage') and arch in n), None)
    return {
        'tag': data.get('tag_name', ''),
        'name': data.get('name') or data.get('tag_name', ''),
        'notes': data.get('body') or '',
        'url': data.get('html_url', ''),
        'image': assets.get(image) if image else None,
        'image_name': image,
        'sha256': (assets.get('SHA256SUMS') or assets.get(image + '.sha256')) if image else None,
        'size': next((a.get('size', 0) for a in data.get('assets', []) if a['name'] == image), 0),
    }


def can_install():
    """(ok, reason). Updating needs a writable directory next to the running AppImage."""
    if installed_by_apt():
        return False, 'installed from the APT repository'
    if os.name == 'nt':
        return (True, '') if getattr(sys, 'frozen', False) else (False, 'running from source (update with git pull)')
    if sys.platform == 'darwin':
        return False, 'download the new TerminalIDEA-macos-%s.zip from the releases page (or: brew upgrade terminal-idea)' % ('arm64' if platform.machine() == 'arm64' else 'x64')
    target = appimage_path()
    if not target:
        return False, 'running from source (update with git pull)'
    d = os.path.dirname(os.path.realpath(target))
    if not os.access(d, os.W_OK):
        return False, 'no write permission for %s' % d
    return True, ''


def download_and_install(info, progress=None, timeout=30):
    """Download the release AppImage, verify SHA-256, atomically replace the running file. Returns its path."""
    ok, why = can_install()
    if not ok:
        raise RuntimeError(why)
    if not info.get('image') or not info.get('sha256'):
        raise RuntimeError('the release has no installer with a checksum')
    if os.name == 'nt':      # download the installer; it runs after the IDE exits (see run_pending_installer)
        import tempfile
        target = os.path.join(tempfile.gettempdir(), 'TerminalIDEA-Setup-x64.exe')
        if os.path.exists(target):
            os.remove(target)
        open(target, 'wb').close()
    else:
        target = os.path.realpath(appimage_path())
    with _get(info['sha256'], timeout) as r:
        sums = r.read().decode('utf-8', 'replace')
    name = info.get('image_name') or ''
    lines = [l.split() for l in sums.splitlines() if l.strip()]
    if len(lines) == 1:                       # old style <file>.sha256
        expected = lines[0][0].lower()
    else:                                     # SHA256SUMS: "<hash>  <file>" per line
        expected = next((p[0].lower() for p in lines if len(p) > 1 and p[-1].lstrip('*') == name), '')
    if not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise RuntimeError('invalid checksum file')
    tmp = os.path.join(os.path.dirname(target), '.%s.update' % os.path.basename(target))
    h = hashlib.sha256()
    done = 0
    try:
        with _get(info['image'], timeout) as r, open(tmp, 'wb') as f:
            total = int(r.headers.get('Content-Length') or info.get('size') or 0)
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress and total:
                    progress(done / total)
        if h.hexdigest() != expected:
            raise RuntimeError('checksum mismatch — download discarded')
        os.chmod(tmp, 0o755)
        os.replace(tmp, target)
        global pending_installer
        if os.name == 'nt':
            pending_installer = target
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return target
