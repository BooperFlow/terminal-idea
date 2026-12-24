"""The AI assistants of the IDE in one list. An assistant is a class of chat (see ClaudeChat in claude.py) with:

    key        'claude' — in the settings
    name       'Claude' — the title of its tool window and of the menu items ("Ask Claude…")
    product    'Claude Code' — the program
    icon       '✦'
    find()     the path of the program, or None
    ask_once(prompt, cwd, on_done, timeout)   one question without a chat; on_done(text, error) on a worker thread
    and the chat itself: command(), environment(), message(), send(), load_sessions(), fullscreen_args()…
    efforts    ('low', 'high', …) — the levels of effort it knows, weakest first; () when it has none
    effort_args(level)   the arguments that ask for that level; ask_once(…, effort=level) when a level is chosen

Claude Code and OpenCode come with the IDE. More are added
  - without code: assistants.json in the settings folder lists programs that answer a prompt (see cliassistant.py);
  - by a plugin: tidea.assistants.register(SomeChat).
"""
# Where the IDE asks an assistant, and how hard it should think there (File > AI Effort…; settings 'ai_effort')
PLACES = [('chat', 'Chat, and the questions sent to it'), ('complete', 'Code completion as you type'),
          ('edit', 'Edits of the code (Edit with Claude…)'), ('commit_message', 'Commit messages'),
          ('review', 'Reviews of the changes')]
LEVELS = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max')        # from the weakest

NAMES = []          # the names of the tool windows of all assistants, in order (a list that stays the same object)
_BY_KEY = {}


def register(chat):
    """Add an assistant (a class of chat); one with the same key is replaced."""
    old = _BY_KEY.get(chat.key)
    _BY_KEY[chat.key] = chat
    if old is not None and old.name in NAMES:
        NAMES[NAMES.index(old.name)] = chat.name
    elif chat.name not in NAMES:
        NAMES.append(chat.name)
    import sys
    if 'tidea.i18n' in sys.modules:
        sys.modules['tidea.i18n'].forget_messages()        # its name in the Russian texts
    return chat


def all_assistants():
    order = {n: i for i, n in enumerate(NAMES)}
    return sorted(_BY_KEY.values(), key=lambda c: order.get(c.name, 99))


def by_name(name):
    return next((c for c in _BY_KEY.values() if c.name == name), None)


def by_key(key):
    return _BY_KEY.get(key)


def chosen(settings):
    """The names of the assistants chosen in the settings ('assistant': a key, or 'both'/'all' for every one)."""
    value = settings.get('assistant') or 'claude'
    if value in ('both', 'all'):
        return tuple(NAMES)
    c = by_key(value)
    return (c.name,) if c else (NAMES[0],)


def choices():
    """[(label, value)] for the settings: each assistant, then all of them."""
    items = [(c.product, c.key) for c in all_assistants()]
    if len(items) > 1:
        items.append((' + '.join(label for label, _ in items), 'both'))
    return items


def effort(settings, place, chat):
    """The level of effort for a place, as the assistant knows it; '' for the assistant's own default.
    A level it does not know becomes the nearest weaker one it knows (or its weakest)."""
    level = (settings.get('ai_effort') or {}).get(place)
    level = level if isinstance(level, str) else ''
    known = tuple(getattr(chat, 'efforts', ()) or ()) if chat else ()
    if level not in LEVELS or not known:
        return ''
    if level in known:
        return level
    weaker = [k for k in known if k in LEVELS and LEVELS.index(k) < LEVELS.index(level)]
    return weaker[-1] if weaker else known[0]


def icon(name):
    c = by_name(name)
    return getattr(c, 'icon', '✦') if c else None


_loaded = False


def load():
    """The assistants that come with the IDE, then those of assistants.json."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    from .claude import ClaudeChat
    from .opencode import OpenCodeChat
    register(ClaudeChat)
    register(OpenCodeChat)
    from .cliassistant import load_user_assistants
    for chat in load_user_assistants():
        register(chat)


def reload():
    """assistants.json again (after it was edited): its assistants replace the ones it had before."""
    from .cliassistant import CommandChat, load_user_assistants
    for key, chat in list(_BY_KEY.items()):
        if issubclass(chat, CommandChat):
            del _BY_KEY[key]
            if chat.name in NAMES:
                NAMES.remove(chat.name)
    found = load_user_assistants()
    for chat in found:
        register(chat)
    from . import i18n
    i18n.forget_messages()                  # also when an assistant was only removed
    return found


EXAMPLE = """[
  {"name": "Gemini", "product": "Gemini CLI", "command": ["gemini", "-p", "{prompt}"], "interactive": ["gemini"],
   "install": "npm install -g @google/gemini-cli", "edits": true, "icon": "◆"},
  {"name": "Ollama", "command": ["ollama", "run", "llama3.2"], "icon": "◎"}
]
"""
