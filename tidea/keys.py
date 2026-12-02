"""Keyboard decoding: turns curses input into names like 'C-s', 'M-S-Up', 'S-F10', 'Paste'."""
import curses
import time

_CTRL_NAMES = {
    '\t': 'Tab', '\n': 'Enter', '\r': 'Enter', '\x7f': 'Backspace', '\x08': 'C-Backspace',
    '\x00': 'C-Space', '\x1f': 'C-/', '\x1c': 'C-\\', '\x1d': 'C-]', '\x1e': 'C-^',
}

_KEY_NAMES = {
    curses.KEY_UP: 'Up', curses.KEY_DOWN: 'Down', curses.KEY_LEFT: 'Left', curses.KEY_RIGHT: 'Right',
    curses.KEY_HOME: 'Home', curses.KEY_END: 'End', curses.KEY_PPAGE: 'PgUp', curses.KEY_NPAGE: 'PgDn',
    curses.KEY_DC: 'Del', curses.KEY_IC: 'Insert', curses.KEY_BACKSPACE: 'Backspace',
    curses.KEY_ENTER: 'Enter', curses.KEY_BTAB: 'S-Tab', curses.KEY_SLEFT: 'S-Left',
    curses.KEY_SRIGHT: 'S-Right', curses.KEY_SR: 'S-Up', curses.KEY_SF: 'S-Down',
    curses.KEY_SHOME: 'S-Home', curses.KEY_SEND: 'S-End', curses.KEY_SDC: 'S-Del', curses.KEY_SIC: 'S-Insert',
    curses.KEY_SPREVIOUS: 'S-PgUp', curses.KEY_SNEXT: 'S-PgDn', curses.KEY_RESIZE: 'Resize',
    curses.KEY_MOUSE: 'Mouse', curses.KEY_B2: 'Center', curses.KEY_A1: 'Home', curses.KEY_C1: 'End',
    curses.KEY_A3: 'PgUp', curses.KEY_C3: 'PgDn',
}

_TI_BASE = {'kLFT': 'Left', 'kRIT': 'Right', 'kUP': 'Up', 'kDN': 'Down', 'kHOM': 'Home', 'kEND': 'End',
            'kDC': 'Del', 'kIC': 'Insert', 'kPRV': 'PgUp', 'kNXT': 'PgDn'}
_TI_MODS = {'2': 'S-', '3': 'M-', '4': 'M-S-', '5': 'C-', '6': 'C-S-', '7': 'C-M-', '8': 'C-M-S-'}
_FMODS = ['', 'S-', 'C-', 'C-S-', 'M-', 'M-S-']
_SS3 = {'P': 'F1', 'Q': 'F2', 'R': 'F3', 'S': 'F4', 'A': 'Up', 'B': 'Down', 'C': 'Right', 'D': 'Left',
        'H': 'Home', 'F': 'End'}
_CSI_TILDE = {'1': 'Home', '2': 'Insert', '3': 'Del', '4': 'End', '5': 'PgUp', '6': 'PgDn', '7': 'Home', '8': 'End',
              '15': 'F5', '17': 'F6', '18': 'F7', '19': 'F8', '20': 'F9', '21': 'F10', '23': 'F11', '24': 'F12'}
_CSI_LETTER = {'A': 'Up', 'B': 'Down', 'C': 'Right', 'D': 'Left', 'H': 'Home', 'F': 'End',
               'P': 'F1', 'Q': 'F2', 'R': 'F3', 'S': 'F4'}


def _int_name(ch):
    name = _KEY_NAMES.get(ch)
    if name:
        return name
    if curses.KEY_F0 < ch <= curses.KEY_F0 + 72:
        n = ch - curses.KEY_F0
        return _FMODS[(n - 1) // 12] + 'F%d' % ((n - 1) % 12 + 1)
    try:
        kn = curses.keyname(ch).decode('ascii', 'replace')
    except Exception:
        return 'Key%d' % ch
    for base, label in _TI_BASE.items():
        if kn.startswith(base) and kn[len(base):] in _TI_MODS:
            return _TI_MODS[kn[len(base):]] + label
    return kn


def _char_name(ch):
    if ch in _CTRL_NAMES:
        return _CTRL_NAMES[ch]
    o = ord(ch)
    if o < 32:
        return 'C-' + chr(o + 96)
    return ch


def _csi_name(body):
    """Decode a raw CSI sequence body like '1;5A' or '15;2~' that curses didn't recognize."""
    if not body:
        return None
    final = body[-1]
    params = body[:-1].split(';')
    mod = ''
    if len(params) > 1 and params[1].isdigit():
        m = int(params[1]) - 1
        mod = ('C-' if m & 4 else '') + ('M-' if m & 2 else '') + ('S-' if m & 1 else '')
    if final == '~':
        base = _CSI_TILDE.get(params[0])
    else:
        base = _CSI_LETTER.get(final)
    if base:
        return mod + base
    return None


# ЙЦУКЕН -> QWERTY by key position, so Alt+F / Alt+Enter-style shortcuts work with the Russian layout.
_RU = 'йцукенгшщзхъфывапролджэячсмитьбюё'
_EN = "qwertyuiop[]asdfghjkl;'zxcvbnm,.`"
RU_TO_QWERTY = dict(zip(_RU, _EN))
RU_TO_QWERTY.update(zip(_RU.upper(), _EN.upper()))


class KeyReader:
    def __init__(self, win):
        self.win = win

    def _next(self, wait_ms=30):
        self.win.timeout(wait_ms)
        try:
            return self.win.get_wch()
        except curses.error:
            return None

    def read(self, timeout_ms):
        self.win.timeout(timeout_ms)
        try:
            ch = self.win.get_wch()
        except curses.error:
            return None
        except KeyboardInterrupt:
            return 'C-c'
        if isinstance(ch, int):
            return _int_name(ch)
        if ch != '\x1b':
            return _char_name(ch)
        nxt = self._next(25)
        if nxt is None:
            return 'Esc'
        if isinstance(nxt, int):
            name = _int_name(nxt)
            return name if name.startswith('M-') else 'M-' + name
        if nxt == '\x1b':
            return 'Esc'
        if nxt == '[':
            body = ''
            while True:
                c = self._next(30)
                if c is None or isinstance(c, int):
                    break
                body += c
                if '\x40' <= c <= '\x7e' and c != '[':
                    break
                if len(body) > 16:
                    break
            if body == '200~':
                return ('Paste', self._read_paste())
            name = _csi_name(body)
            return name or 'Unknown'
        if nxt == 'O':
            c = self._next(30)
            if isinstance(c, str) and c in _SS3:
                return _SS3[c]
            return 'M-S-o'
        name = _char_name(nxt)
        name = RU_TO_QWERTY.get(name, name)
        if len(name) == 1:
            if name.isupper():
                return 'M-S-' + name.lower()
            return 'M-' + name
        if name.startswith('C-'):
            return 'C-M-' + name[2:]
        return 'M-' + name

    def _read_paste(self):
        out = []
        deadline = time.time() + 5
        while time.time() < deadline:
            c = self._next(100)
            if c is None:
                continue
            if isinstance(c, int):
                if c == curses.KEY_ENTER:
                    out.append('\n')
                continue
            out.append(c)
            if len(out) >= 6 and ''.join(out[-6:]) == '\x1b[201~':
                del out[-6:]
                break
        return ''.join(out).replace('\r\n', '\n').replace('\r', '\n')
