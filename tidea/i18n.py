"""User interface language: English or Russian (Settings > Interface language; 'auto' follows the system locale)."""
import os
import re
from functools import lru_cache

_lang = None





def system_is_russian():
    for v in ('LC_ALL', 'LC_MESSAGES', 'LANG', 'LANGUAGE'):
        val = os.environ.get(v, '')
        if val:
            return val.lower().startswith(('ru', 'uk', 'be'))
    if os.name == 'nt':
        try:
            import ctypes
            return (ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF) in (0x19, 0x22, 0x23)
        except Exception:  # noqa: BLE001
            return False
    return False


def lang():
    global _lang
    if _lang is None:
        try:
            from .updater import settings
            pref = settings().get('ui_lang', 'auto')
        except Exception:  # noqa: BLE001
            pref = 'auto'
        _lang = pref if pref in ('en', 'ru') else ('ru' if system_is_russian() else 'en')
    return _lang


def set_lang(value):
    global _lang
    _lang = None
    from .updater import settings, save_settings
    st = settings()
    st['ui_lang'] = value
    save_settings(st)
    lang()


def tr(s):
    """Translate a UI string (exact match, ignoring surrounding spaces)."""
    if not s or lang() != 'ru':
        return s
    exact = _tables()[0]
    t = exact.get(s)
    if t is not None:
        return t
    core = s.strip()
    t = exact.get(core)
    if t is not None and core:
        return s.replace(core, t, 1)
    return s


_VALUE = re.compile(r'(?P<plural>(?<=[a-z])(?<!%[sdf])%s)|%[-\d.]*[sdf]')


def load_messages(text):
    """Lines "English => Russian" -> ({exact text: translation}, [(number of fixed characters, pattern, template)])."""
    exact, patterns = {}, []
    for line in text.strip().split('\n'):
        en, ru = line.split(' => ', 1)
        if '%' not in en:
            exact[en] = ru.replace('{{', '{').replace('}}', '}')
            continue
        rx, pos = '', 0
        for m in _VALUE.finditer(en):
            rx += re.escape(en[pos:m.start()])
            rx += '(?:s|es)?' if m.group('plural') else r'(-?\d+)' if m.group().endswith('d') else r'([\d.]+)' if m.group().endswith('f') else '(.*?)'
            pos = m.end()
        patterns.append((len(_VALUE.sub('', en)), re.compile(rx + re.escape(en[pos:]) + r'\Z', re.S), ru))
    return exact, patterns


def _tables():
    """({English: Russian}, [(pattern, template)]) of ru.py, once; the texts written for Claude also with the name of every
    other assistant (assistant.ai_text). The labels of LABELS win over MESSAGES."""
    global _messages
    if _messages is None:
        from .ru import LABELS, MESSAGES, PATTERNS
        from .assistant import ai_text
        from . import assistants
        names = [c.name for c in assistants.all_assistants() if c.name != 'Claude'] or ['OpenCode']
        lines = [x for x in (MESSAGES + '\n' + LABELS).split('\n') if x.strip()]
        claude = [x for x in lines if 'Claude' in x]
        exact, patterns = load_messages('\n'.join(lines + [ai_text(x, n) for n in names for x in claude]))
        regex = [(len(re.sub(r'\((?!\?).*?\)|[\^$\\]', '', p)), re.compile(p), t) for p, t in PATTERNS]
        _messages = exact, [x[1:] for x in sorted(patterns + regex, key=lambda x: -x[0])]
    return _messages


@lru_cache(maxsize=2000)
def _russian(s):
    exact, patterns = _tables()
    if s in exact:
        return exact[s]
    for rx, tmpl in patterns:
        m = rx.match(s)
        if m:
            return tmpl.format(*m.groups())
    return s


_messages = None


def forget_messages():
    """The assistants changed (assistants.json): the messages are made again with their names."""
    global _messages
    _messages = None
    _russian.cache_clear()


def trm(s):
    """Translate a message: exact strings, then known patterns."""
    if not s or lang() != 'ru':
        return s
    t = tr(s)
    return t if t != s else _russian(s)
