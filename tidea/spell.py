"""Spelling in Russian and English: the comments and strings of code, Markdown and text files, commit messages.

The words are checked by hunspell or aspell of the system (their ispell mode); what looks like code is left alone: words with
digits, underscores or capitals inside, abbreviations, names that the code around uses, paths, addresses. Alt+Enter on a word
underlined offers the corrections and keeps a word in the dictionary of the user."""
import glob
import os
import re
import shutil
import subprocess
import sys
import threading
import time

from .i18n import trm
from .widgets import ListItem, ListPopup

WORD = re.compile(r"[A-Za-zА-Яа-яЁё]+(?:['’][A-Za-z]+)?")
IDENT = re.compile(r'[^\W\d]\w*')
URL = re.compile(r'\b(?:https?|ftp|file)://\S+|\b[\w.+-]+@[\w-]+\.[\w.]+|(?:[\w.-]*[/\\])+[\w.-]+')
CODE_SPAN = re.compile(r'`[^`]*`')
PROGRAMMING = set('''api apis args arg argv async await bool boolean config configs const cpu css csv dict dir dirs enum env eof func gcc github
gradle html http https init int ints json jvm kwargs lang linux localhost lsp maven mkdir npm param params pid pip png py regex repo repos
sql src stdin stdout stderr str struct sudo svg tcp todo tuple ui uri url urls utf vars xml yaml yml ide ides jdk jre kotlin rust golang
javascript typescript nodejs postgres postgresql mysql mariadb sqlite docker podman kubernetes kubectl jupyter ipynb tidea macos ios
lambda lambdas getter setter getters setters boolean namespace namespaces middleware frontend backend runtime runtimes subprocess
filename filenames username timestamp timestamps hostname offline online plugin plugins readme changelog'''.split())
INSTALL = ('add the language in the settings of Windows (Time & Language)' if os.name == 'nt' else
           'sudo apt install hunspell hunspell-en-us hunspell-ru (or brew install hunspell)')


def script_of(word):
    return 'ru' if re.search('[А-Яа-яЁё]', word) else 'en'


def looks_like_code(word, line, start):
    """Words that belong to code, not to language."""
    if len(word) < 3 or len(word) > 40:
        return True
    if re.search(r'[a-zа-яё][A-ZА-ЯЁ]', word) or word.isupper() and len(word) > 1:
        return True                                         # camelCase, ABBREVIATIONS
    end = start + len(word)
    before, after = line[start - 1:start], line[end:end + 1]
    if before and before in '_.$@#\\/' or after and (after in '_$(\\/' or after == '.' and line[end + 1:end + 2].isalpha()):
        return True                                         # foo_bar, obj.field, call(, a/path
    return word.lower() in PROGRAMMING


# ====================================================================== the checkers of the system
def hunspell_dict(lang):
    """The path of a dictionary of hunspell for 'en' or 'ru' (without .dic), or None."""
    names = {'en': ('en_US', 'en_GB', 'en_CA', 'en_AU'), 'ru': ('ru_RU', 'ru')}[lang]
    dirs = ['/usr/share/hunspell', '/usr/share/myspell', '/usr/share/myspell/dicts', '/usr/local/share/hunspell', '/opt/homebrew/share/hunspell',
            os.path.expanduser('~/Library/Spelling'), '/Library/Spelling', os.path.expanduser('~/.local/share/hunspell')]
    for d in dirs + os.environ.get('DICPATH', '').split(os.pathsep):
        for n in names:
            if d and os.path.exists(os.path.join(d, n + '.dic')) and os.path.exists(os.path.join(d, n + '.aff')):
                return os.path.join(d, n)
    return None


def aspell_has(lang):
    try:
        out = subprocess.run(['aspell', 'dump', 'dicts'], capture_output=True, text=True, timeout=10).stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        return False
    return lang in out or any(d.startswith(lang + '_') for d in out)


TAGS = {'en': 'en-US', 'ru': 'ru-RU'}


class WinChecker:
    """The spell checker of Windows (ISpellChecker, Windows 8 and newer, through COM): the languages that Windows has."""
    CLSID = '{7AB36653-1796-484B-BDFA-E74F1DB7C1DC}'
    IID = '{8E018A9D-2415-4677-BF08-794EA61F94BB}'

    def __init__(self, lang):
        import ctypes
        self.ct = ctypes
        self.tag = TAGS[lang]
        self.lock = threading.Lock()
        self._init_thread()
        factory = self._create()
        try:
            supported = ctypes.c_int()
            self._call(factory, 4, (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)), self.tag, ctypes.byref(supported))
            if not supported.value:
                raise OSError('Windows has no dictionary for %s' % self.tag)
            checker = ctypes.c_void_p()
            self._call(factory, 5, (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)), self.tag, ctypes.byref(checker))
            self.checker = checker
        finally:
            self._release(factory)

    def _init_thread(self):
        self.ct.windll.ole32.CoInitializeEx(None, 0)            # COINIT_MULTITHREADED: any thread may use the checker

    def _guid(self, text):
        g = (self.ct.c_byte * 16)()
        self.ct.oledll.ole32.CLSIDFromString(self.ct.c_wchar_p(text), self.ct.byref(g))
        return g

    def _create(self):
        obj = self.ct.c_void_p()
        self.ct.oledll.ole32.CoCreateInstance(self.ct.byref(self._guid(self.CLSID)), None, 1, self.ct.byref(self._guid(self.IID)),
                                              self.ct.byref(obj))           # CLSCTX_INPROC_SERVER
        return obj

    def _call(self, obj, index, argtypes, *args):
        ct = self.ct
        vtable = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p)))[0]
        fn = ct.WINFUNCTYPE(ct.HRESULT, ct.c_void_p, *argtypes)(vtable[index])
        return fn(obj, *args)

    def _release(self, obj):
        if obj and obj.value:
            ct = self.ct
            vtable = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p)))[0]
            ct.WINFUNCTYPE(ct.c_ulong, ct.c_void_p)(vtable[2])(obj)

    def check(self, word):
        """-> None when the word is right, else [suggestions]."""
        ct = self.ct
        with self.lock:
            self._init_thread()
            errors = ct.c_void_p()
            self._call(self.checker, 4, (ct.c_wchar_p, ct.POINTER(ct.c_void_p)), word, ct.byref(errors))   # Check
            try:
                err = ct.c_void_p()
                found = self._call(errors, 3, (ct.POINTER(ct.c_void_p),), ct.byref(err)) == 0 and err.value   # Next: S_OK
                self._release(err)
            finally:
                self._release(errors)
            if not found:
                return None
            words = ct.c_void_p()
            self._call(self.checker, 5, (ct.c_wchar_p, ct.POINTER(ct.c_void_p)), word, ct.byref(words))       # Suggest
            res = []
            try:
                while len(res) < 10:
                    text, got = ct.c_void_p(), ct.c_ulong()
                    if self._call(words, 3, (ct.c_ulong, ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_ulong)), 1, ct.byref(text),
                                  ct.byref(got)) != 0 or not got.value:
                        break
                    res.append(ct.wstring_at(text.value))
                    ct.windll.ole32.CoTaskMemFree(text)
            finally:
                self._release(words)
            return res

    def close(self):
        self._release(self.checker)


_WINDOWS_HAS = {}


def windows_has(lang):
    if os.name != 'nt':
        return False
    if lang not in _WINDOWS_HAS:
        try:
            WinChecker(lang).close()
            _WINDOWS_HAS[lang] = True
        except (OSError, AttributeError, ValueError):
            _WINDOWS_HAS[lang] = False
    return _WINDOWS_HAS[lang]


def checker_command(lang):
    if os.name == 'nt' and not shutil.which('hunspell') and not shutil.which('aspell'):
        return ['windows', TAGS[lang]] if windows_has(lang) else None
    if shutil.which('hunspell'):
        d = hunspell_dict(lang)
        if d:
            return ['hunspell', '-a', '-i', 'utf-8', '-d', d]
    if shutil.which('aspell') and aspell_has(lang):
        return ['aspell', '-a', '--lang=' + lang, '--encoding=utf-8']
    return None


class Checker:
    """One process of hunspell or aspell in ispell mode, for one language."""

    def __new__(cls, lang):
        cmd = checker_command(lang)
        if cmd and cmd[0] == 'windows':
            return WinChecker(lang)
        return super().__new__(cls)

    def __init__(self, lang):
        cmd = checker_command(lang)
        if not cmd:
            raise OSError('no dictionary for %s' % lang)
        kw = {'creationflags': 0x08000000} if os.name == 'nt' else {}
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kw)
        self.proc.stdout.readline()                         # the banner
        self.lock = threading.Lock()

    def check(self, word):
        """-> None when the word is right, else [suggestions]."""
        with self.lock:
            self.proc.stdin.write(('^%s\n' % word).encode('utf-8'))
            self.proc.stdin.flush()
            result = None
            while True:
                line = self.proc.stdout.readline().decode('utf-8', 'replace').rstrip('\n')
                if not line:
                    return result
                if line[0] == '&':
                    result = [s.strip() for s in line.split(':', 1)[1].split(',')][:10]
                elif line[0] == '#':
                    result = []

    def close(self):
        try:
            self.proc.kill()
        except OSError:
            pass


class Speller:
    """The words that were checked, and the checkers; works in a thread of its own."""

    def __init__(self):
        self.known = {}                                     # word -> None (right) or [suggestions]
        self.checkers = {}
        self.missing = set()                                # languages without a dictionary
        self.pending = set()
        self.lock = threading.Lock()
        self.busy = False

    def result(self, word):
        return self.known.get(word, 'unknown')

    def ask(self, words, done):
        """Check the words that are new, in the background; done() when they are known."""
        with self.lock:
            new = [w for w in dict.fromkeys(words) if w not in self.known and w not in self.pending]
            self.pending.update(new)
        if not new:
            return

        def work():
            for w in new:
                lang = script_of(w)
                res = None
                if lang not in self.missing:
                    try:
                        c = self.checkers.get(lang) or self.checkers.setdefault(lang, Checker(lang))
                        res = c.check(w)
                        if res is not None and w[0].isupper():          # a name at the start of a sentence is checked small too
                            if c.check(w.lower()) is None:
                                res = None
                    except (OSError, ValueError):
                        self.missing.add(lang)
                self.known[w] = res
                self.pending.discard(w)
            done()
        threading.Thread(target=work, daemon=True).start()

    def close(self):
        for c in self.checkers.values():
            c.close()
        self.checkers = {}


# ====================================================================== the words of a buffer
def text_kind(b):
    """'code' (comments and strings), 'text' (all of it) or None."""
    if not b or not b.path or getattr(b, 'big', False):
        return None
    name = b.path.lower()
    if name.endswith(('.md', '.markdown', '.txt', '.rst', '.adoc')) or os.path.basename(name) in ('commit_editmsg', 'readme'):
        return 'text'
    if b.lang:
        return 'code'
    if getattr(b, 'syntax', None) in ('yaml', 'toml', 'ini', 'html', 'sql', 'css', 'scss'):
        return 'code'
    return None


def words_of_line(line, kinds=None):
    """[(start, end, word)] to check in a line; kinds: [(start, end)] of the comments and strings, None for all of the line."""
    if kinds is not None and not kinds:
        return []
    blocked = [(m.start(), m.end()) for m in URL.finditer(line)] + [(m.start(), m.end()) for m in CODE_SPAN.finditer(line)]
    res = []
    for m in WORD.finditer(line):
        s, e, w = m.start(), m.end(), m.group().rstrip("'’")
        if kinds is not None and not any(a <= s and e <= b for a, b in kinds):
            continue
        if any(a <= s < b for a, b in blocked) or looks_like_code(w, line, s):
            continue
        res.append((s, s + len(w), w))
    return res


class SpellMixin:
    @property
    def speller(self):
        sp = self.__dict__.get('_speller')
        if sp is None:
            sp = self.__dict__['_speller'] = Speller()
        return sp

    def spell_on(self):
        from .updater import settings
        return settings().get('spell', True) is not False

    def toggle_spell(self):
        from .updater import save_settings, settings
        st = settings()
        st['spell'] = not self.spell_on()
        save_settings(st)
        if st['spell'] and not checker_command('en') and not checker_command('ru'):
            self.status('Spelling needs a dictionary: %s' % INSTALL, error=True)
        else:
            self.status('Spelling is checked' if st['spell'] else 'Spelling is not checked')
        self.dirty = True

    def user_words(self):
        from .project import CONFIG_HOME
        found = set()
        for path in [os.path.join(CONFIG_HOME, 'words.txt')] + ([os.path.join(self.project.cfg_dir, 'words.txt')] if self.project else []):
            try:
                with open(path, encoding='utf-8') as f:
                    found.update(w.strip().lower() for w in f if w.strip())
            except OSError:
                pass
        return found

    def add_word(self, word):
        from .project import CONFIG_HOME
        os.makedirs(CONFIG_HOME, exist_ok=True)
        with open(os.path.join(CONFIG_HOME, 'words.txt'), 'a', encoding='utf-8') as f:
            f.write(word + '\n')
        self.__dict__.pop('_user_words', None)
        self.status('"%s" is in your dictionary now' % word)
        self.dirty = True

    def _words(self):
        cached = self.__dict__.get('_user_words')
        if cached is None or time.time() - cached[0] > 5:
            cached = self.__dict__['_user_words'] = (time.time(), self.user_words())
        return cached[1]

    def spell_marks(self, b, li):
        """[(start, end)] of the misspelled words of a line that is shown."""
        kind = text_kind(b) if self.spell_on() else None
        if kind is None:
            return []
        memo = self.__dict__.setdefault('_spell_memo', {})
        key = (b.uid, li)
        stamp = (b.version if time.time() - b.edit_time > 1.5 or li == b.row else -1, len(self.speller.known), self.__dict__.get('_user_words', (0,))[0])
        hit = memo.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        if len(memo) > 5000:
            memo.clear()
        marks = self._spell_marks(b, li, kind)
        memo[key] = (stamp, marks)
        return marks

    def _spell_marks(self, b, li, kind):
        line = b.lines[li]
        if kind == 'code':
            spans = [(s, e) for s, e, k in b.hl.tokens(li) if k in ('comment', 'doc', 'string')]
            words = words_of_line(line, spans)
        else:
            if li in self.fenced(b):
                return []
            words = words_of_line(line)
        if not words:
            return []
        names = self.code_names(b, li) if kind == 'code' else ()
        mine = self._words()
        todo, marks = [], []
        for s, e, w in words:
            if w.lower() in mine or w in names:
                continue
            r = self.speller.result(w)
            if r == 'unknown':
                todo.append(w)
            elif r is not None:
                marks.append((s, e))
        if todo:
            self.speller.ask(todo, lambda: setattr(self, 'dirty', True))
        return marks

    def fenced(self, b):
        """The rows of the code blocks of Markdown (``` … ```)."""
        cache = self.__dict__.setdefault('_fences', {})
        hit = cache.get(b.uid)
        if hit is None or hit[0] != b.version:
            rows, inside = set(), False
            for i in range(min(len(b.lines), 20000)):
                if b.lines[i].lstrip().startswith(('```', '~~~')):
                    rows.add(i)
                    inside = not inside
                elif inside or b.lines[i].startswith('    ') and b.path.lower().endswith(('.md', '.markdown')):
                    rows.add(i)
            hit = cache[b.uid] = (b.version, rows)
        return hit[1]

    def code_names(self, b, li):
        """The names in the code (outside comments and strings) of the lines around: they are no misspellings."""
        cache = self.__dict__.setdefault('_code_names', {})
        part = li // 200
        key = (b.uid, part)
        hit = cache.get(key)
        if hit is not None and hit[0] != b.version and time.time() - b.edit_time < 1.5:
            return hit[1]                               # while you type: those of a moment ago
        if hit is None or hit[0] != b.version:
            names = set()
            for i in range(max(0, part * 200 - 300), min(len(b.lines), part * 200 + 500)):
                line = b.lines[i]
                for s, e, k in b.hl.tokens(i):
                    if k not in ('comment', 'doc', 'string'):
                        names.update(IDENT.findall(line[s:e]))
            if len(cache) > 200:
                cache.clear()
            hit = cache[key] = (b.version, names)
        return hit[1]

    def word_at_caret(self, b):
        for s, e in self.spell_marks(b, b.row):
            if s <= b.col <= e:
                return s, e, b.lines[b.row][s:e]
        return None

    def quick_fix(self):
        b = self.buf
        hit = self.word_at_caret(b) if b else None
        if not hit:
            return super().quick_fix()
        s, e, word = hit
        sugg = self.speller.result(word) or []
        items = [ListItem(x, trm('instead of %s') % word, ('fix', x), 'action') for x in sugg[:8]]
        items.append(ListItem(trm('Add "%s" to the dictionary') % word, '~/.config/terminal-idea/words.txt', ('add', word), 'action'))
        items.append(ListItem(trm('Other actions…'), '', ('more', None), 'action'))

        def pick(it):
            what, value = it.value
            if what == 'fix':
                b.snapshot('edit')
                b.lines[b.row] = b.lines[b.row][:s] + value + b.lines[b.row][e:]
                b.col = s + len(value)
                b.changed(b.row)
            elif what == 'add':
                self.add_word(value)
            else:
                super(SpellMixin, self).quick_fix()
        self.popups.append(ListPopup(trm('Spelling: %s') % word, items, pick, width=70))

    # ---------- commit messages
    def misspelled_text(self, text):
        """[(word, [suggestions])] of a text, checked now (a commit message is short)."""
        mine = self._words()
        words = [w for line in text.split('\n') if not line.startswith('#') for _, _, w in words_of_line(line) if w.lower() not in mine]
        if not words or not self.spell_on():
            return []
        done = threading.Event()
        self.speller.ask(words, done.set)
        end = time.time() + 5
        while any(self.speller.result(w) == 'unknown' for w in words) and time.time() < end:
            time.sleep(0.02)
        return [(w, self.speller.result(w)) for w in dict.fromkeys(words) if self.speller.result(w) not in (None, 'unknown')]

    def git_commit_with(self, paths, msg, amend=False, push=False):
        wrong = self.misspelled_text(msg)
        if wrong and getattr(self, '_spell_accepted', None) != msg:
            self._spell_accepted = msg
            return trm('Check the spelling: %s — commit again to keep it') % ', '.join(
                '%s (%s)' % (w, s[0]) if s else w for w, s in wrong[:5])
        return super().git_commit_with(paths, msg, amend, push)

    def stop_services(self):
        sp = self.__dict__.pop('_speller', None)
        if sp:
            sp.close()
        return super().stop_services()

    def menus_base(self):
        menus = super().menus_base()
        for title, items in menus:
            if title == 'View':
                at = next((i for i, it in enumerate(items) if it and it[0] == 'Semantic Highlighting'), len(items) - 1)
                items.insert(at + 1, ('Spelling: On' if self.spell_on() else 'Spelling: Off', '', self.toggle_spell))
        return menus


def available():
    return [lang for lang in ('en', 'ru') if checker_command(lang)]


__all__ = ['SpellMixin', 'Checker', 'words_of_line', 'available', 'glob', 'sys']
