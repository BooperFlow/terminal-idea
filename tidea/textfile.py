"""Text files on disk: encoding, byte order mark and line endings survive an edit.

Every edit of a project file goes through here, so a windows-1251 source, a CRLF file or a UTF-8 BOM
is written back the way it was read."""
import difflib
import hashlib
import os
import re
import shutil
import stat

BOM = b'\xef\xbb\xbf'
EOL_NAMES = {'\n': 'LF', '\r\n': 'CRLF', '\r': 'CR'}
# offered by File > File Encoding…; all the single-byte ones keep every byte they can decode
ENCODINGS = ['utf-8', 'windows-1251', 'windows-1252', 'cp866', 'koi8-r', 'iso-8859-1']
_EOL = re.compile(r'\r\n|\n|\r')
_WORD = re.compile(r'[^\W\d_]+')


class FileChanged(OSError):
    """The file on disk is not the one the editor read."""


def digest(data):
    return hashlib.sha1(data).hexdigest()


def _is_russian(text):
    """Does text decoded as windows-1251 look like Russian (whole Cyrillic words), not like 'cafй'?"""
    good = bad = 0
    for m in _WORD.finditer(text):
        w = m.group()
        cyr = sum('Ѐ' <= c <= 'ӿ' for c in w)
        if cyr == len(w):
            good += 1
        elif cyr:
            bad += 1
    return good > 0 and good >= bad


def decode_bytes(data):
    """Decode file bytes: UTF-8 first, then windows-1251 (Russian sources), then windows-1252, then ISO 8859-1."""
    if data.startswith(BOM):
        data = data[3:]
    try:
        return data.decode('utf-8'), 'utf-8'
    except UnicodeDecodeError:
        pass
    try:
        text = data.decode('cp1251')
        if _is_russian(text):
            return text, 'windows-1251'
    except UnicodeDecodeError:
        pass
    try:
        return data.decode('cp1252'), 'windows-1252'
    except UnicodeDecodeError:
        return data.decode('iso-8859-1'), 'iso-8859-1'


class Format:
    """How a text is stored: encoding, BOM and line endings (a mixed file remembers the ending of each line)."""

    def __init__(self, text='', encoding='utf-8', bom=False):
        self.encoding, self.bom = encoding, bom
        self.set_eols(text)

    def set_eols(self, text):
        crlf = text.count('\r\n')
        counts = {'\n': text.count('\n') - crlf, '\r\n': crlf, '\r': text.count('\r') - crlf}
        self.eol = max(counts, key=counts.get)
        self.mixed = None
        if sum(1 for n in counts.values() if n) > 1:
            self.mixed = (normalize(text).split('\n'), _EOL.findall(text))

    @property
    def eol_name(self):
        return 'Mixed' if self.mixed else EOL_NAMES[self.eol]

    def join(self, lines):
        """The text with its line endings; lines kept from a mixed file keep their own ending."""
        if not self.mixed:
            return self.eol.join(lines)
        old, old_eols = self.mixed
        eols = [self.eol] * len(lines)
        n = min(len(old), len(lines))
        a = 0
        while a < n and old[a] == lines[a]:
            a += 1
        z = 0
        while z < n - a and old[-1 - z] == lines[-1 - z]:
            z += 1
        pairs = [(i, i) for i in range(a)] + [(len(old) - 1 - i, len(lines) - 1 - i) for i in range(z)]
        mid_old, mid_new = old[a:len(old) - z], lines[a:len(lines) - z]
        if len(mid_old) == len(mid_new):        # edited in place
            pairs += [(a + i, a + i) for i in range(len(mid_old))]
        elif len(mid_old) * len(mid_new) < 4000000:
            for i, j, size in difflib.SequenceMatcher(None, mid_old, mid_new, autojunk=False).get_matching_blocks():
                pairs += [(a + i + k, a + j + k) for k in range(size)]
        for i, j in pairs:
            if i < len(old_eols):
                eols[j] = old_eols[i]
        return ''.join(line + eol for line, eol in zip(lines[:-1], eols)) + lines[-1]

    def encode(self, lines):
        """-> (bytes, encoding really used): UTF-8 when the text has characters the encoding cannot store."""
        text = self.join(lines)
        enc = self.encoding
        try:
            data = text.encode(enc)
        except UnicodeEncodeError:
            enc = 'utf-8'
            data = text.encode('utf-8', 'replace')
        return (BOM if self.bom and enc in ('utf-8', self.encoding) else b'') + data, enc


def normalize(text):
    return text.replace('\r\n', '\n').replace('\r', '\n')


def parse(data, encoding=None):
    """File bytes -> (text with \\n line endings, Format). encoding: the one the user chose, if any."""
    text = enc = None
    bom = False
    if encoding and encoding != 'utf-8':
        try:
            text, enc = data.decode(encoding), encoding
        except (UnicodeDecodeError, LookupError):
            text = None
    if text is None:
        text, enc = decode_bytes(data)
        bom = data.startswith(BOM)              # also before text that is no UTF-8 after all: it is written back
    return normalize(text), Format(text, enc, bom)


def open_regular(path):
    """open(path, 'rb') for a file of a project. A pipe or a device is an OSError: reading it could wait or go on for ever."""
    def opener(name, flags):
        fd = os.open(name, flags | getattr(os, 'O_NONBLOCK', 0))         # a pipe nobody writes to is opened at once
        mode = os.fstat(fd).st_mode
        if stat.S_ISREG(mode) or stat.S_ISDIR(mode):                    # a folder: open() says so itself
            return fd
        os.close(fd)
        raise OSError('not a regular file')
    return open(path, 'rb', opener=opener)


def read(path):
    """-> (text, Format); raises OSError."""
    with open_regular(path) as f:
        return parse(f.read())


def read_text(path, default=''):
    """Text of a project file with \\n line endings; default when it cannot be read."""
    try:
        return read(path)[0]
    except OSError:
        return default


def write_bytes(path, data):
    """Replace the file in one step. Read-only files are refused; hard links and files in a folder where nothing can
    be created are written in place. A link is kept: its target gets the new text, as in other editors. The temporary
    file has a name nobody can guess and is made new, so a link that someone put in its place is not followed, and it
    is on the disk (fsync) before it replaces the file."""
    import tempfile
    path = os.path.realpath(path)
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    exists = os.path.exists(path)
    if exists and not os.access(path, os.W_OK):
        raise PermissionError(13, 'the file is read-only', path)
    fd = tmp = None
    if not (exists and os.stat(path).st_nlink > 1):
        try:
            fd, tmp = tempfile.mkstemp(dir=d, prefix='.%s.' % digest(os.path.basename(path).encode('utf-8', 'replace'))[:12],
                                       suffix='.tidea-tmp')
        except OSError:
            if not exists:
                raise
    if fd is None:
        with open(path, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if exists:
            shutil.copymode(path, tmp)
        else:
            os.chmod(tmp, 0o666 & ~_UMASK)           # a new file gets the usual permissions, not those of a temporary one
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


_UMASK = os.umask(0)
os.umask(_UMASK)


def rewrite(path, text):
    """Put new text into a file that is not open in the editor, in the format it already has."""
    fmt = read(path)[1] if os.path.exists(path) else Format()
    write_bytes(path, fmt.encode(normalize(text).split('\n'))[0])


def common_encoding(paths):
    """Encoding for a compiler that takes one for all files: the only one used besides ASCII, else UTF-8."""
    found = set()
    for p in paths:
        try:
            with open(p, 'rb') as f:
                data = f.read()
        except OSError:
            continue
        if not data.isascii():
            found.add(decode_bytes(data)[1])
    return found.pop() if len(found) == 1 else 'utf-8'
