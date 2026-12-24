"""The error log of the IDE (error.log in the cache folder).

crash() writes every error that reached the user; note() is for an error the IDE goes on after (a feature then
does nothing), and writes it once per place and kind, so a loop that fails again and again does not fill the log.
"""
import os
import sys
import threading
import time
import traceback

from .osdep import cache_home

LIMIT = 2000000          # bytes; a longer log is started again
_noted = set()
_lock = threading.Lock()


def path():
    return os.path.join(cache_home(), 'error.log')


def _write(text):
    try:
        os.makedirs(cache_home(), exist_ok=True)
        log = path()
        with _lock, open(log, 'w' if os.path.exists(log) and os.path.getsize(log) > LIMIT else 'a', encoding='utf-8',
                         errors='backslashreplace') as f:
            f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + text.rstrip('\n') + '\n\n')
    except OSError:
        pass


def crash():
    """In an except block: the whole traceback."""
    _write(traceback.format_exc())


def note(what=''):
    """In an except block: the error and where it happened, the first time this place has this kind of error."""
    kind, exc, tb = sys.exc_info()
    if kind is None:
        return
    caller = sys._getframe(1)
    key = (caller.f_code.co_filename, caller.f_lineno, kind)
    with _lock:
        if key in _noted:
            return
        _noted.add(key)
    head = 'Ignored%s at %s:%d (%s)\n' % (' while ' + what if what else '', os.path.basename(caller.f_code.co_filename),
                                         caller.f_lineno, caller.f_code.co_name)
    _write(head + ''.join(traceback.format_exception(kind, exc, tb)))
