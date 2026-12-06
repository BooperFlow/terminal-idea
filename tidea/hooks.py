"""Places where every part of the IDE adds its own piece: the menus, stopping the services.

A part defines a method of the hook's name (add_menus, on_stop_services) and does not call super(): the IDE calls
each of them itself, so the order of the parts in App does not matter, and one that fails does not keep the others
from running (its error goes to the error log).
"""
from . import errlog

NAMES = ('add_menus', 'on_stop_services')       # every part may have its own: they are not overrides


def each(obj, name, base_first=False):
    """The methods `name` of every class of obj, the class that comes first in App first (or last), then those of its
    parts that are objects of their own (obj.parts, see Part)."""
    mro = type(obj).__mro__
    for k in (reversed(mro) if base_first else mro):
        f = vars(k).get(name)
        if f is not None:
            yield f.__get__(obj, type(obj))
    for part in getattr(obj, 'parts', ()):
        f = getattr(type(part), name, None)
        if f is not None:
            yield f.__get__(part, type(part))


class Part:
    """A part of the IDE that is an object of its own instead of a mixin of App: it reaches the IDE through self.app, and
    App reaches it through the attribute named in PARTS (app.py). It may have add_menus and on_stop_services like a mixin."""

    def __init__(self, app):
        self.app = app


def call_all(obj, name, *args, base_first=False):
    for f in each(obj, name, base_first):
        try:
            f(*args)
        except Exception:  # noqa: BLE001 - the other parts still run
            errlog.note(name)


def menu_add(menus, menu, after, entries, before=False):
    """Insert entries into a menu after the item labelled `after` (before it, with before=True); at the end of the
    menu when it has no such item, so a part whose neighbour is gone still shows its items. False: no such menu."""
    for title, items in menus:
        if title == menu:
            idx = next((i for i, it in enumerate(items) if it and it[0] == after), None)
            if idx is None:
                items.extend(entries)
            else:
                at = idx if before else idx + 1
                items[at:at] = entries
            return True
    return False
