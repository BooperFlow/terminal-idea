"""Parsed Java sources of big projects, kept between runs: reading them back is much faster than parsing again."""
import hashlib
import io
import os
import pickle
import time
import zlib

from . import __version__, javaparse
from .osdep import cache_home

ALLOWED = {('tidea.javaparse', n) for n in ('FileInfo', 'TypeInfo', 'Member')} | {('builtins', 'set')}


class Reader(pickle.Unpickler):
    """Only creates the parser's own objects, whatever the file contains."""

    def find_class(self, module, name):
        if (module, name) not in ALLOWED:
            raise pickle.UnpicklingError('%s.%s' % (module, name))
        return getattr(javaparse, name) if module == 'tidea.javaparse' else set


def _path(root):
    return os.path.join(cache_home(), 'index', hashlib.sha1(root.encode('utf-8', 'replace')).hexdigest()[:20])


def load(root):
    """{path: (mtime, size, packed contents)}; {} when there is none or another version wrote it."""
    try:
        with open(_path(root), 'rb') as f:
            data = Reader(f).load()
        return data['files'] if data['version'] == __version__ else {}
    except Exception:  # noqa: BLE001 - a damaged cache is the same as none
        return {}


def get(cache, path, stamp):
    hit = cache.get(path)
    if not hit or hit[:2] != stamp[1:]:
        return None
    try:
        return Reader(io.BytesIO(zlib.decompress(hit[2]))).load()
    except Exception:  # noqa: BLE001
        return None


def save(root, parsed, old):
    """parsed: {path: ('disk', mtime, size, FileInfo)}; what old has already is not packed again."""
    files, new = {}, 0
    for f, (_, mtime, size, info) in parsed.items():
        hit = old.get(f) if old else None
        if hit and hit[:2] == (mtime, size):
            files[f] = hit
        else:
            files[f] = (mtime, size, zlib.compress(pickle.dumps(info, 4), 1))
            new += 1
    if not new:
        return
    try:
        p = _path(root)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + '.tmp', 'wb') as f:
            pickle.dump({'version': __version__, 'files': files}, f, 4)
        os.replace(p + '.tmp', p)
        for n in os.listdir(os.path.dirname(p)):                 # projects not opened for a month
            q = os.path.join(os.path.dirname(p), n)
            if time.time() - os.path.getmtime(q) > 30 * 86400:
                os.remove(q)
    except (OSError, RecursionError):
        pass
