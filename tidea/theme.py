"""Darcula-like color theme mapped onto the terminal's 256-color palette."""
import curses

DARCULA = {
    'bg': '#2B2B2B', 'fg': '#A9B7C6',
    'gutter_bg': '#313335', 'line_no': '#606366', 'line_no_cur': '#A4A3A3',
    'cur_line': '#323232', 'selection': '#214283',
    'panel_bg': '#3C3F41', 'panel_fg': '#BBBBBB', 'panel_sel': '#2F65CA', 'panel_sel_inactive': '#0D293E',
    'header_bg': '#45494A', 'border': '#555555', 'dim': '#787878', 'bright': '#DDDDDD',
    'keyword': '#CC7832', 'string': '#6A8759', 'number': '#6897BB', 'comment': '#808080',
    'doc': '#629755', 'annotation': '#BBB529', 'method_decl': '#FFC66D', 'constant': '#9876AA',
    'todo': '#A8C023', 'escape': '#CC7832', 'builtin': '#8888C6',
    'exec_bg': '#2D5070', 'bp_bg': '#4A2B2B', 'bp': '#E05555', 'inline_val': '#7A8A99',
    'error': '#FF6B68', 'error_bg': '#5E3838', 'warning': '#BE9117', 'warning_bg': '#52503A',
    'brace_bg': '#3B514D', 'search_bg': '#32593D', 'search_cur_bg': '#155221',
    'accent': '#4A88C7', 'green': '#5FB760', 'red': '#E06C75', 'blue': '#589DF6', 'yellow': '#E5C07B',
    'popup_bg': '#3C3F41', 'popup_sel': '#2F65CA', 'popup_border': '#646464', 'match': '#FFC66D',
    'tab_active_bg': '#4E5254', 'tab_bg': '#3C3F41', 'stdin': '#5FB760', 'link': '#589DF6',
    'white': '#FFFFFF', 'black': '#000000', 'status_bg': '#3C3F41',
}

_BASIC = [(0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0), (0, 0, 238), (205, 0, 205), (0, 205, 205), (229, 229, 229)]
_LEVELS = [0, 95, 135, 175, 215, 255]


def _hex(h):
    h = h.lstrip('#')
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _dist(a, b):
    return (a[0] - b[0]) ** 2 * 3 + (a[1] - b[1]) ** 2 * 4 + (a[2] - b[2]) ** 2 * 2


def to_256(h):
    rgb = _hex(h)
    best, bd = 16, 1 << 60
    for i, (r, g, b) in enumerate(((r, g, b) for r in _LEVELS for g in _LEVELS for b in _LEVELS)):
        d = _dist(rgb, (r, g, b))
        if d < bd:
            best, bd = 16 + i, d
    for i in range(24):
        v = 8 + 10 * i
        d = _dist(rgb, (v, v, v))
        if d < bd:
            best, bd = 232 + i, d
    return best


def to_8(h):
    rgb = _hex(h)
    return min(range(8), key=lambda i: _dist(rgb, _BASIC[i]))


class Theme:
    def __init__(self, palette=None):
        self.p = dict(palette or DARCULA)
        self.colors = curses.COLORS if curses.has_colors() else 0
        self.max_pairs = curses.COLOR_PAIRS if curses.has_colors() else 0
        self._color_cache = {}
        self._pair_cache = {}
        self._attr_cache = {}
        self._next_pair = 1
        self.italic = getattr(curses, 'A_ITALIC', 0)

    def color(self, name):
        c = self._color_cache.get(name)
        if c is None:
            h = self.p.get(name, name)
            if self.colors >= 256:
                c = to_256(h)
            elif self.colors >= 8:
                c = to_8(h)
            else:
                c = -1
            self._color_cache[name] = c
        return c

    def attr(self, fg='fg', bg='bg', flags=''):
        key = (fg, bg, flags)
        a = self._attr_cache.get(key)
        if a is not None:
            return a
        a = 0
        if self.colors:
            pk = (self.color(fg), self.color(bg))
            pair = self._pair_cache.get(pk)
            if pair is None:
                if self._next_pair < self.max_pairs:
                    pair = self._next_pair
                    self._next_pair += 1
                    try:
                        curses.init_pair(pair, pk[0], pk[1])
                    except curses.error:
                        pair = 0
                else:
                    pair = 0
                self._pair_cache[pk] = pair
            a = curses.color_pair(pair)
        if 'b' in flags:
            a |= curses.A_BOLD
        if 'i' in flags:
            a |= self.italic
        if 'u' in flags:
            a |= curses.A_UNDERLINE
        if 'r' in flags:
            a |= curses.A_REVERSE
        if 'd' in flags:
            a |= curses.A_DIM
        self._attr_cache[key] = a
        return a
