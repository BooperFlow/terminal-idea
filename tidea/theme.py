"""Color themes (Darcula, IntelliJ Light, High Contrast) mapped onto truecolor / 256 / 16-color terminals."""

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
    'usage_bg': '#344134', 'usage_mark': '#6E8E6E',
    'diff_add_bg': '#294436', 'diff_del_bg': '#4D3434', 'vcs_add': '#5B8F5D', 'vcs_mod': '#4C7FAE', 'vcs_del': '#8A8F94',
    'blame': '#7F8B95',
    'error': '#FF6B68', 'error_bg': '#5E3838', 'warning': '#BE9117', 'warning_bg': '#52503A',
    'brace_bg': '#3B514D', 'search_bg': '#32593D', 'search_cur_bg': '#155221',
    'accent': '#4A88C7', 'green': '#5FB760', 'red': '#E06C75', 'blue': '#589DF6', 'yellow': '#E5C07B',
    'popup_bg': '#3C3F41', 'popup_sel': '#2F65CA', 'popup_border': '#646464', 'match': '#FFC66D',
    'tab_active_bg': '#4E5254', 'tab_bg': '#3C3F41', 'stdin': '#5FB760', 'link': '#589DF6',
    'white': '#FFFFFF', 'black': '#000000', 'status_bg': '#3C3F41',
    'inlay_bg': '#3B3B3B', 'inlay_fg': '#8C8C8C', 'indent_guide': '#393B3C', 'sticky_bg': '#313335',
    'rb1': '#E8BA36', 'rb2': '#D670D6', 'rb3': '#57A8F5', 'cov_hit': '#4E8A4E', 'cov_miss': '#A04848',
    'tip_bg': '#4B4D4D', 'bookmark': '#C8A65A', 'hover_bg': '#4A5157',
}

LIGHT = dict(DARCULA, **{
    'bg': '#FFFFFF', 'fg': '#080808',
    'gutter_bg': '#F5F5F5', 'line_no': '#ADADAD', 'line_no_cur': '#404040',
    'cur_line': '#F5F8FE', 'selection': '#A6D2FF', 'hover_bg': '#E1E8F2',
    'panel_bg': '#F2F2F2', 'panel_fg': '#202020', 'panel_sel': '#D4E2FF', 'panel_sel_inactive': '#E4E4E4',
    'header_bg': '#E6E6E6', 'border': '#C9C9C9', 'dim': '#7A7A7A', 'bright': '#000000',
    'keyword': '#0033B3', 'string': '#067D17', 'number': '#1750EB', 'comment': '#8C8C8C',
    'doc': '#8C8C8C', 'annotation': '#9E880D', 'method_decl': '#00627A', 'constant': '#871094',
    'todo': '#008DDE', 'escape': '#0037A6', 'builtin': '#000080',
    'exec_bg': '#C5D8F5', 'bp_bg': '#FAE3E3', 'bp': '#DB5C5C', 'inline_val': '#6E7A87',
    'usage_bg': '#E5F2E5', 'usage_mark': '#5FA35F',
    'diff_add_bg': '#D7F0D9', 'diff_del_bg': '#F5D5D5', 'vcs_add': '#5FA35F', 'vcs_mod': '#4B83CD', 'vcs_del': '#9A9A9A',
    'blame': '#808080',
    'error': '#E03030', 'error_bg': '#F7D4D4', 'warning': '#B08000', 'warning_bg': '#F6EBBC',
    'brace_bg': '#99CCFF', 'search_bg': '#FFE48A', 'search_cur_bg': '#F5B731',
    'accent': '#3574F0', 'green': '#2E8B2E', 'red': '#C9302C', 'blue': '#2F65CA', 'yellow': '#9E7A00',
    'popup_bg': '#FFFFFF', 'popup_sel': '#D4E2FF', 'popup_border': '#B0B0B0', 'match': '#0033B3',
    'tab_active_bg': '#FFFFFF', 'tab_bg': '#ECECEC', 'stdin': '#2E8B2E', 'link': '#2F65CA',
    'status_bg': '#ECECEC',
    'inlay_bg': '#EDEDED', 'inlay_fg': '#808080', 'indent_guide': '#E6E6E6', 'sticky_bg': '#F5F5F5',
    'rb1': '#B8860B', 'rb2': '#A3249F', 'rb3': '#1E64C8', 'cov_hit': '#7CC47C', 'cov_miss': '#E58B8B',
    'tip_bg': '#F7F7F7', 'bookmark': '#B08000',
})

HIGH_CONTRAST = dict(DARCULA, **{
    'bg': '#000000', 'fg': '#FFFFFF',
    'gutter_bg': '#000000', 'line_no': '#C0C0C0', 'line_no_cur': '#FFFFFF',
    'cur_line': '#1A1A1A', 'selection': '#1D5AFF', 'hover_bg': '#3A3A00',
    'panel_bg': '#000000', 'panel_fg': '#FFFFFF', 'panel_sel': '#1D5AFF', 'panel_sel_inactive': '#333333',
    'header_bg': '#202020', 'border': '#FFFFFF', 'dim': '#D0D0D0', 'bright': '#FFFFFF',
    'keyword': '#FFA500', 'string': '#7CFC00', 'number': '#66CCFF', 'comment': '#B0B0B0',
    'doc': '#7CFC00', 'annotation': '#FFFF00', 'method_decl': '#FFD700', 'constant': '#FF80FF',
    'builtin': '#99AAFF', 'inline_val': '#C0C0C0',
    'error': '#FF4040', 'error_bg': '#600000', 'warning': '#FFD700', 'warning_bg': '#404000',
    'popup_bg': '#000000', 'popup_sel': '#1D5AFF', 'popup_border': '#FFFFFF',
    'tab_active_bg': '#1D5AFF', 'tab_bg': '#000000', 'status_bg': '#000000',
    'inlay_bg': '#202020', 'inlay_fg': '#D0D0D0', 'indent_guide': '#404040', 'sticky_bg': '#101010',
    'rb1': '#FFD700', 'rb2': '#FF80FF', 'rb3': '#66CCFF', 'cov_hit': '#00C000', 'cov_miss': '#FF4040', 'tip_bg': '#202020',
})

FALLBACK = {'hover_bg': 'panel_sel_inactive'}
THEMES = {'Darcula': DARCULA, 'IntelliJ Light': LIGHT, 'High Contrast': HIGH_CONTRAST}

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
    """Styles are (fg, bg, flags) tuples; sgr() turns them into escape sequences for the frame renderer.
    24-bit colors when the terminal supports them (COLORTERM=truecolor), otherwise the 256/16-color palette."""

    def __init__(self, palette=None):
        import os
        self.p = dict(palette or DARCULA)
        ct = os.environ.get('COLORTERM', '').lower()
        term = os.environ.get('TERM', '')
        ncolors = 256 if '256' in term else 8
        if ct in ('truecolor', '24bit') or term.endswith(('-direct', 'kitty')) or os.environ.get('TIDEA_TRUECOLOR') == '1' \
                or os.name == 'nt' or os.environ.get('WT_SESSION'):
            self.mode = 'rgb'
        elif ncolors >= 256 or '256' in term or os.environ.get('VTE_VERSION'):
            self.mode = '256'
        elif ncolors >= 8:
            self.mode = '16'
        else:
            self.mode = 'mono'
        vte = int(os.environ.get('VTE_VERSION', '0') or 0)
        self.undercurl = self.mode == 'rgb' and (vte >= 5102 or term in ('xterm-kitty', 'foot', 'wezterm') or
                                                  os.environ.get('TERM_PROGRAM') in ('WezTerm', 'ghostty', 'iTerm.app'))
        self._sgr = {}
        self._hex = {}

    def attr(self, fg='fg', bg='bg', flags=''):
        return (fg, bg, flags)

    def _rgb(self, name):
        h = self._hex.get(name)
        if h is None:
            h = self.p.get(name) or self.p.get(FALLBACK.get(name, ''), name)     # themes of users may not have the newer colours
            if not (isinstance(h, str) and h.startswith('#') and len(h) == 7):
                h = '#A9B7C6'
            self._hex[name] = h = (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16))
        return h

    def _color(self, name, ground):
        r, g, b = self._rgb(name)
        hexv = '#%02X%02X%02X' % (r, g, b)
        if self.mode == 'rgb':
            return '%d;2;%d;%d;%d' % (38 if ground == 'fg' else 48, r, g, b)
        if self.mode == '256':
            return '%d;5;%d' % (38 if ground == 'fg' else 48, to_256(hexv))
        if self.mode == '16':
            return str((30 if ground == 'fg' else 40) + to_8(hexv))
        return None

    def sgr(self, style):
        s = self._sgr.get(style)
        if s is not None:
            return s
        fg, bg, flags = style
        parts = ['0']
        if 'f' in flags:      # "faded": blend the text color into the background (unused code)
            fr, fgg, fb = self._rgb(fg)
            br, bgg, bb = self._rgb(bg)
            fg = '#%02X%02X%02X' % (int(fr * 0.5 + br * 0.5), int(fgg * 0.5 + bgg * 0.5), int(fb * 0.5 + bb * 0.5))
            if self.mode not in ('rgb', '256'):
                flags += 'd'
        for name, ground in ((fg, 'fg'), (bg, 'bg')):
            c = self._color(name, ground)
            if c:
                parts.append(c)
        if 'b' in flags:
            parts.append('1')
        if 'd' in flags:
            parts.append('2')
        if 'i' in flags:
            parts.append('3')
        if 'r' in flags:
            parts.append('7')
        s = '\x1b[' + ';'.join(parts) + 'm'
        if 'w' in flags and self.undercurl:      # wavy red underline for errors, like IntelliJ
            r, g, b = self._rgb('error')
            s += '\x1b[4:3m\x1b[58:2::%d:%d:%dm' % (r, g, b)
        elif 'u' in flags or 'w' in flags:
            s += '\x1b[4m'
        self._sgr[style] = s
        return s
