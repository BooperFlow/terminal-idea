"""Signatures of the releases: an OpenPGP signature (as `gpg --detach-sign` makes it) by an Ed25519 key, checked in Python.

The releases are signed with the key of the APT repository (packaging/apt/terminal-idea-archive-keyring.asc); its public part
is RELEASE_KEY below. An update is installed only when the list of checksums it comes with is signed by that key, so a
release that someone else made (a stolen account) is not installed.
"""
import hashlib

# Ed25519 public key of packaging/apt/terminal-idea-archive-keyring.asc (fingerprint D7389F18502C6720BE96CFBD8E16088216A9CFA6)
RELEASE_KEY = bytes.fromhex('5c5029a920767ba663e27828013d207d89a3c0b6182bbd74ebffaa6f02077c06')


class BadSignature(Exception):
    pass


# ---------------------------------------------------------------- Ed25519 (RFC 8032, verification only)
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _add(a, b):
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    A, B = (y1 - x1) * (y2 - x2) % _P, (y1 + x1) * (y2 + x2) % _P
    C, Dd = 2 * t1 * t2 * _D % _P, 2 * z1 * z2 % _P
    E, F, G, H = B - A, Dd - C, Dd + C, B + A
    return E * F % _P, G * H % _P, F * G % _P, E * H % _P


def _mul(s, pt):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, pt)
        pt = _add(pt, pt)
        s >>= 1
    return q


def _equal(a, b):
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _x(y, sign):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _I % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _point(s):
    if len(s) != 32:
        return None
    y = int.from_bytes(s, 'little')
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_G = (_x(_GY, 0), _GY, 1, _x(_GY, 0) * _GY % _P)


def ed25519_verify(public, message, sig):
    """True when sig (64 bytes) is the signature of message by the key public (32 bytes)."""
    if len(public) != 32 or len(sig) != 64:
        return False
    A, R = _point(public), _point(sig[:32])
    if A is None or R is None:
        return False
    s = int.from_bytes(sig[32:], 'little')
    if s >= _L:
        return False
    k = int.from_bytes(hashlib.sha512(sig[:32] + public + message).digest(), 'little') % _L
    return _equal(_mul(s, _G), _add(R, _mul(k, A)))


# ---------------------------------------------------------------- OpenPGP
HASHES = {8: hashlib.sha256, 9: hashlib.sha384, 10: hashlib.sha512}


def _packets(data):
    """(tag, body) of the packets of binary OpenPGP data."""
    i = 0
    while i < len(data):
        head = data[i]
        if not head & 0x80:
            raise BadSignature('not OpenPGP data')
        if head & 0x40:                                     # new format
            tag, i = head & 0x3f, i + 1
            first = data[i]
            if first < 192:
                size, i = first, i + 1
            elif first < 224:
                size, i = ((first - 192) << 8) + data[i + 1] + 192, i + 2
            elif first == 255:
                size, i = int.from_bytes(data[i + 1:i + 5], 'big'), i + 5
            else:
                raise BadSignature('partial packets are not used in signatures')
        else:                                               # old format
            tag, kind, i = (head >> 2) & 0x0f, head & 3, i + 1
            if kind == 3:
                raise BadSignature('a packet of unknown size')
            n = (1, 2, 4)[kind]
            size, i = int.from_bytes(data[i:i + n], 'big'), i + n
        yield tag, data[i:i + size]
        i += size


def _mpi(b, i):
    bits = int.from_bytes(b[i:i + 2], 'big')
    n = (bits + 7) // 8
    return b[i + 2:i + 2 + n], i + 2 + n


def verify(data, signature, public=None):
    """Raise BadSignature unless signature (binary, from gpg --detach-sign) is a signature of data by the key."""
    public = RELEASE_KEY if public is None else public
    try:
        packets = [body for tag, body in _packets(dearmor(signature)) if tag == 2]
    except (IndexError, ValueError) as e:
        raise BadSignature('a damaged signature (%s)' % e)
    if not packets:
        raise BadSignature('no signature')
    for body in packets:
        if len(body) < 6 or body[0] != 4 or body[1] not in (0, 1):
            continue                                    # version 4, of a binary or text document
        algo, hash_algo = body[2], body[3]
        if algo not in (22, 27) or hash_algo not in HASHES:     # EdDSA (legacy) or Ed25519
            continue
        hashed_len = int.from_bytes(body[4:6], 'big')
        hashed = body[:6 + hashed_len]
        i = 6 + hashed_len
        unhashed_len = int.from_bytes(body[i:i + 2], 'big')
        i += 2 + unhashed_len
        left16, i = body[i:i + 2], i + 2
        if algo == 22:
            r, i = _mpi(body, i)
            s, i = _mpi(body, i)
            sig = r.rjust(32, b'\0') + s.rjust(32, b'\0')
        else:
            sig = body[i:i + 64]
        h = HASHES[hash_algo](data)
        h.update(hashed + b'\x04\xff' + len(hashed).to_bytes(4, 'big'))
        digest = h.digest()
        if digest[:2] != left16:
            continue
        if ed25519_verify(public, digest, sig):
            return True
    raise BadSignature('the signature is not of this file by the key of Terminal IDEA')


def dearmor(data):
    """Binary OpenPGP data of an armored text ("-----BEGIN PGP …"); binary data as it is."""
    import base64
    if isinstance(data, str):
        data = data.encode('ascii', 'replace')
    if not data.lstrip().startswith(b'-----BEGIN PGP'):
        return data
    lines = data.decode('ascii', 'replace').strip().splitlines()
    start = next((i for i, l in enumerate(lines) if not l.strip()), 0) + 1        # after the headers
    body = [l.strip() for l in lines[start:] if l.strip() and not l.startswith(('=', '-----'))]
    try:
        return base64.b64decode(''.join(body))
    except ValueError as e:
        raise BadSignature('damaged armor (%s)' % e)


def public_key_of(armored):
    """The Ed25519 key in an armored OpenPGP public key (to write RELEASE_KEY)."""
    for tag, b in _packets(dearmor(armored)):
        if tag == 6 and b[0] == 4 and b[5] in (22, 27):
            if b[5] == 27:
                return b[6:38]
            oid_len = b[6]
            point, _ = _mpi(b, 7 + oid_len)
            return point[1:] if len(point) == 33 and point[0] == 0x40 else point
    raise BadSignature('no Ed25519 key')
