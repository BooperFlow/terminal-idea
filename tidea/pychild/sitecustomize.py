"""Put on PYTHONPATH of a program that is debugged: a Python program it starts connects to the debugger of the IDE too.

Only new Python programs (subprocess, multiprocessing with spawn) are debugged; a forked copy of a process is not.
"""
import os
import sys


def _connect():
    port, helper = os.environ.get('TIDEA_DEBUG_CHILD_PORT'), os.environ.get('TIDEA_DEBUG_HELPER')
    argv = getattr(sys, 'orig_argv', sys.argv)
    if not port or not helper or any(a.endswith('pydebug_helper.py') for a in argv):
        return                                  # the program the IDE started itself
    try:
        with open(helper, encoding='utf-8') as f:
            code = compile(f.read(), helper, 'exec')
        exec(code, {'__name__': 'tidea_child', '__file__': helper, 'PORT': int(port)})
    except Exception as e:  # noqa: BLE001 - the program runs on without the debugger
        sys.stderr.write('[the debugger cannot follow this process: %s]\n' % e)


def _chain():
    """A sitecustomize of the user's own, which this one hides."""
    here = os.path.dirname(os.path.abspath(__file__))
    mod = sys.modules.pop('sitecustomize', None)
    keep = sys.path[:]
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or '.') != here]
    try:
        import sitecustomize  # noqa: F401
    except ImportError:
        pass
    finally:
        sys.path[:] = keep
        if mod is not None and 'sitecustomize' not in sys.modules:
            sys.modules['sitecustomize'] = mod


_chain()
_connect()
