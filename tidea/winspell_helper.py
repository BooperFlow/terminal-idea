"""The spell checker of Windows in a process of its own, answering like hunspell -a: a crash in COM ends only this process.

Run: python winspell_helper.py en-US   (or tidea.exe --winspell en-US);  --probe: exit code 0 when Windows has the language.
"""
import faulthandler
import os
import sys
import threading


class WinChecker:
    """The spell checker of Windows (ISpellChecker, Windows 8 and newer, through COM): the languages that Windows has."""
    CLSID = '{7AB36653-1796-484B-BDFA-E74F1DB7C1DC}'
    IID = '{8E018A9D-2415-4677-BF08-794EA61F94BB}'

    def __init__(self, lang):
        import ctypes
        self.ct = ctypes
        self.tag = lang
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




def main(argv):
    tag = argv[0]
    log = os.environ.get('TIDEA_WINSPELL_LOG')
    if log:
        try:
            faulthandler.enable(open(log, 'a'))            # why it ended, if it crashes
        except OSError:
            faulthandler.enable()
    try:
        c = WinChecker(tag)
    except (OSError, AttributeError, ValueError) as e:
        sys.stderr.write('%s\n' % e)
        return 2
    if '--probe' in argv:
        c.close()
        return 0
    out = sys.stdout
    out.write('@(#) Windows spell checking %s\n' % tag)
    out.flush()
    for line in sys.stdin:
        word = line.rstrip('\r\n').lstrip('^').strip()
        if word:
            r = c.check(word)
            if r is None:
                out.write('*\n')
            elif r:
                out.write('& %s %d 0: %s\n' % (word, len(r), ', '.join(r)))
            else:
                out.write('# %s 0\n' % word)
        out.write('\n')
        out.flush()
    c.close()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
