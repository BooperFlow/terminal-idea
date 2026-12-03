"""Line coverage for Python programs and pytest runs (no third-party packages).

usage: python pycov_helper.py OUT.json ROOT script.py [args...]
       python pycov_helper.py OUT.json ROOT -m module [args...]
Writes {"hits": {file: [line, ...]}} for files under ROOT when the program ends.
"""
import atexit
import json
import os
import runpy
import sys
import threading

OUT, ROOT = sys.argv[1], os.path.realpath(sys.argv[2])
ROOT_PREFIX = ROOT + os.sep
HELPER = os.path.realpath(__file__)
hits = {}
_ours = {}


def _is_ours(fn):
    r = _ours.get(fn)
    if r is None:
        try:
            p = os.path.realpath(fn)
        except (OSError, ValueError):
            p = fn
        r = _ours[fn] = (p.startswith(ROOT_PREFIX) and p != HELPER and os.sep + '.venv' + os.sep not in p
                         and os.sep + 'site-packages' + os.sep not in p) and p
    return r


def _local(frame, event, arg):
    if event == 'line':
        p = _ours.get(frame.f_code.co_filename)
        if p:
            s = hits.get(p)
            if s is None:
                s = hits[p] = set()
            s.add(frame.f_lineno)
    return _local


def _global(frame, event, arg):
    p = _is_ours(frame.f_code.co_filename)
    if not p:
        return None
    s = hits.get(p)
    if s is None:
        s = hits[p] = set()
    s.add(frame.f_lineno)
    return _local


def _dump():
    sys.settrace(None)
    try:
        with open(OUT, 'w', encoding='utf-8') as f:
            json.dump({'hits': {k: sorted(v) for k, v in hits.items()}}, f)
    except OSError:
        pass


def main():
    args = sys.argv[3:]
    atexit.register(_dump)
    threading.settrace(_global)
    if args and args[0] == '-m':
        sys.argv = [args[1]] + args[2:]
        sys.settrace(_global)
        runpy.run_module(args[1], run_name='__main__', alter_sys=True)
    else:
        sys.argv = args
        sys.path[0] = os.path.dirname(os.path.abspath(args[0]))
        sys.settrace(_global)
        runpy.run_path(args[0], run_name='__main__')


if __name__ == '__main__':
    main()
