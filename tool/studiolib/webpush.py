"""Web Push from the standard library alone: VAPID (RFC 8292) and the aes128gcm payload encryption (RFC 8291).

The server copy runs in a plain python image with no packages, so the three pieces Web Push needs are here:
the P-256 curve (keys, ECDH, ES256 signatures), HKDF-SHA-256, and AES-128-GCM. They are slow next to a C
library, but a notification is a few hundred bytes and costs a few milliseconds. tool/selftest.py checks them
against the RFC 8291 worked example, NIST's GCM vectors and, where it is installed, the `cryptography` package.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit


class PushError(Exception):
    pass


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    text = str(text or "").strip()
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as err:
        raise PushError("not base64url") from err


# ---------------------------------------------------------------------------- P-256
P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
     0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def on_curve(pt) -> bool:
    if pt is None:
        return False
    x, y = pt
    return 0 <= x < P and 0 <= y < P and (y * y - (x * x * x + A * x + B)) % P == 0


def _double(p1):
    x, y, z = p1
    if not y or not z:
        return (0, 1, 0)
    yy = y * y % P
    s = 4 * x * yy % P
    zz = z * z % P
    m = 3 * (x - zz) * (x + zz) % P  # a = -3
    x3 = (m * m - 2 * s) % P
    return (x3, (m * (s - x3) - 8 * yy * yy) % P, 2 * y * z % P)


def _add(p1, p2):
    if not p1[2]:
        return p2
    if not p2[2]:
        return p1
    x1, y1, z1 = p1
    x2, y2, z2 = p2
    z1z1, z2z2 = z1 * z1 % P, z2 * z2 % P
    u1, u2 = x1 * z2z2 % P, x2 * z1z1 % P
    s1, s2 = y1 * z2 * z2z2 % P, y2 * z1 * z1z1 % P
    if u1 == u2:
        return _double(p1) if s1 == s2 else (0, 1, 0)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    hh = h * h % P
    hhh = h * hh % P
    v = u1 * hh % P
    x3 = (r * r - hhh - 2 * v) % P
    return (x3, (r * (v - x3) - s1 * hhh) % P, h * z1 * z2 % P)


def mul(k: int, pt=G):
    """k times the point, in affine coordinates; None for the point at infinity."""
    acc, add = (0, 1, 0), (pt[0], pt[1], 1)
    for bit in bin(k % N)[2:]:
        acc = _double(acc)
        if bit == "1":
            acc = _add(acc, add)
    x, y, z = acc
    if not z:
        return None
    zi = pow(z, -1, P)
    return (x * zi * zi % P, y * zi * zi * zi % P)


def encode_point(pt) -> bytes:
    return b"\x04" + pt[0].to_bytes(32, "big") + pt[1].to_bytes(32, "big")


def decode_point(raw: bytes):
    if len(raw) != 65 or raw[0] != 4:
        raise PushError("a P-256 public key is 65 bytes starting with 04")
    pt = (int.from_bytes(raw[1:33], "big"), int.from_bytes(raw[33:], "big"))
    if not on_curve(pt):
        raise PushError("that public key is not on the P-256 curve")
    return pt


def new_key() -> tuple[int, bytes]:
    """A private key, and its public key in the uncompressed form browsers use."""
    d = secrets.randbelow(N - 1) + 1
    return d, encode_point(mul(d))


def public_of(d: int) -> bytes:
    return encode_point(mul(d))


def ecdh(d: int, public: bytes) -> bytes:
    shared = mul(d, decode_point(public))
    if shared is None:
        raise PushError("no shared secret with that key")
    return shared[0].to_bytes(32, "big")


def sign(d: int, message: bytes) -> bytes:
    """ES256: an ECDSA P-256 signature over SHA-256, as r and s of 32 bytes each (the JOSE form)."""
    z = int.from_bytes(hashlib.sha256(message).digest(), "big")
    while True:
        k = secrets.randbelow(N - 1) + 1
        r = mul(k)[0] % N
        if not r:
            continue
        s = pow(k, -1, N) * (z + r * d) % N
        if s:
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verify(public: bytes, message: bytes, sig: bytes) -> bool:
    if len(sig) != 64:
        return False
    r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    if not (0 < r < N and 0 < s < N):
        return False
    z = int.from_bytes(hashlib.sha256(message).digest(), "big")
    w = pow(s, -1, N)
    q = decode_point(public)
    j1, j2 = mul(z * w % N), mul(r * w % N, q)
    pt = _add((j1[0], j1[1], 1) if j1 else (0, 1, 0), (j2[0], j2[1], 1) if j2 else (0, 1, 0))
    if not pt[2]:
        return False
    zi = pow(pt[2], -1, P)
    return pt[0] * zi * zi % P % N == r


# ---------------------------------------------------------------------------- HKDF
def hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out, block, i = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([i]), hashlib.sha256).digest()
        out += block
        i += 1
    return out[:length]


# ---------------------------------------------------------------------------- AES-128-GCM
def _sbox() -> list[int]:
    box, p, q = [0] * 256, 1, 1
    while True:  # p runs over the field by 3, q over the inverses by 1/3
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        rot = lambda v, n: ((v << n) | (v >> (8 - n))) & 0xFF  # noqa: E731
        box[p] = q ^ rot(q, 1) ^ rot(q, 2) ^ rot(q, 3) ^ rot(q, 4) ^ 0x63
        if p == 1:
            break
    box[0] = 0x63
    return box


SBOX = _sbox()
XT = [((b << 1) ^ (0x1B if b & 0x80 else 0)) & 0xFF for b in range(256)]


def _expand(key: bytes) -> list[list[int]]:
    words = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        t = list(words[i - 1])
        if i % 4 == 0:
            t = [SBOX[b] for b in t[1:] + t[:1]]
            t[0] ^= rcon
            rcon = XT[rcon]
        words.append([a ^ b for a, b in zip(words[i - 4], t)])
    return [sum(words[r * 4:r * 4 + 4], []) for r in range(11)]


def _block(rounds: list[list[int]], data: bytes) -> bytes:
    s = [a ^ b for a, b in zip(data, rounds[0])]
    for r in range(1, 11):
        s = [SBOX[b] for b in s]
        s = [s[(i + 4 * (i % 4)) % 16] for i in range(16)]  # ShiftRows: byte i is row i % 4, column i // 4
        if r < 10:
            m = []
            for c in range(0, 16, 4):
                a0, a1, a2, a3 = s[c:c + 4]
                m += [XT[a0] ^ XT[a1] ^ a1 ^ a2 ^ a3, a0 ^ XT[a1] ^ XT[a2] ^ a2 ^ a3,
                      a0 ^ a1 ^ XT[a2] ^ XT[a3] ^ a3, XT[a0] ^ a0 ^ a1 ^ a2 ^ XT[a3]]
            s = m
        s = [a ^ b for a, b in zip(s, rounds[r])]
    return bytes(s)


def _gmul(x: int, y: int) -> int:
    z, v = 0, y
    for i in range(127, -1, -1):
        if (x >> i) & 1:
            z ^= v
        v = (v >> 1) ^ (0xE1 << 120) if v & 1 else v >> 1
    return z


def _ghash(h: int, aad: bytes, data: bytes) -> int:
    y = 0
    for chunk in (aad, data):
        for i in range(0, len(chunk), 16):
            y = _gmul(y ^ int.from_bytes(chunk[i:i + 16].ljust(16, b"\0"), "big"), h)
    return _gmul(y ^ ((len(aad) * 8) << 64 | len(data) * 8), h)


def aes_gcm(key: bytes, nonce: bytes, plain: bytes, aad: bytes = b"") -> bytes:
    """AES-128-GCM with a 96-bit nonce: the ciphertext with its 16-byte tag after it."""
    if len(key) != 16 or len(nonce) != 12:
        raise PushError("AES-128-GCM takes a 16-byte key and a 12-byte nonce")
    rounds = _expand(key)
    h = int.from_bytes(_block(rounds, bytes(16)), "big")
    out = bytearray()
    for n, i in enumerate(range(0, len(plain), 16)):
        pad = _block(rounds, nonce + struct.pack(">I", n + 2))
        out += bytes(a ^ b for a, b in zip(plain[i:i + 16], pad))
    tag = _ghash(h, aad, bytes(out)) ^ int.from_bytes(_block(rounds, nonce + b"\0\0\0\1"), "big")
    return bytes(out) + tag.to_bytes(16, "big")


# ---------------------------------------------------------------------------- RFC 8291 and RFC 8292
def encrypt(plain: bytes, ua_public: bytes, auth: bytes, salt: bytes | None = None, as_private: int | None = None) -> bytes:
    """The body of one push message (aes128gcm, one record), for the browser whose keys these are."""
    if len(auth) != 16:
        raise PushError("the subscription's auth secret is 16 bytes")
    if len(plain) > 3800:
        raise PushError("a push message carries at most about 3800 bytes")
    salt = salt or secrets.token_bytes(16)
    if as_private is None:
        as_private, as_public = new_key()
    else:
        as_public = public_of(as_private)
    shared = ecdh(as_private, ua_public)
    ikm = hkdf(auth, shared, b"WebPush: info\0" + ua_public + as_public, 32)
    cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    return salt + struct.pack(">IB", 4096, 65) + as_public + aes_gcm(cek, nonce, plain + b"\x02")


def vapid_header(private: int, endpoint: str, contact: str, now: float | None = None) -> str:
    """The Authorization header for one push service: a JWT for its origin, good for twelve hours."""
    url = urlsplit(endpoint)
    claims = {"aud": f"{url.scheme}://{url.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": contact}
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps(claims, separators=(",", ":")).encode())
    token = head + "." + body
    return f"vapid t={token}.{b64u(sign(private, token.encode()))}, k={b64u(public_of(private))}"


def send(sub: dict, payload: dict, private: int, contact: str, ttl: int = 86400, topic: str = "",
         opener=urllib.request.urlopen, timeout: float = 10) -> int:
    """Send one notification to one browser. Returns the push service's status (201 is delivered to it;
    404 and 410 mean the subscription is gone)."""
    endpoint = str(sub.get("endpoint") or "")
    if urlsplit(endpoint).scheme != "https":
        raise PushError("a push endpoint is an https address")
    keys = sub.get("keys") or {}
    body = encrypt(json.dumps(payload, ensure_ascii=False).encode("utf-8"), unb64u(keys.get("p256dh")), unb64u(keys.get("auth")))
    headers = {"Content-Type": "application/octet-stream", "Content-Encoding": "aes128gcm", "TTL": str(int(ttl)),
               "Urgency": "high", "Authorization": vapid_header(private, endpoint, contact)}
    if topic:
        headers["Topic"] = topic[:32]
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with opener(req, timeout=timeout) as res:
            return int(getattr(res, "status", 0) or res.getcode())
    except urllib.error.HTTPError as err:
        return int(err.code)
