"""Encrypt state before Actions artifact upload. Never upload plaintext source bodies.

Requires cryptography; key is read from GEMINI_API_KEY only, never argv or a file.
Rotation of the API key requires resealing with the old key before replacement.
"""
import argparse
import hashlib
import os
import tarfile
import tempfile
from io import BytesIO
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"PDO-STATE-1\x00"


def key(secret, salt):
    return hashlib.scrypt(secret.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)


def seal(source, output, secret):
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path in sorted(source.rglob("*")):
            if path.is_file() and not path.is_symlink():
                tar.add(path, arcname=path.relative_to(source), recursive=False)
    salt, nonce = os.urandom(16), os.urandom(12)
    ciphertext = AESGCM(key(secret, salt)).encrypt(nonce, buf.getvalue(), MAGIC)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(MAGIC + salt + nonce + ciphertext)


def unseal(source, output, secret):
    raw = source.read_bytes()
    if not raw.startswith(MAGIC):
        raise ValueError("Unknown state format")
    head = len(MAGIC)
    plain = AESGCM(key(secret, raw[head:head+16])).decrypt(raw[head+16:head+28], raw[head+28:], MAGIC)
    output.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=BytesIO(plain), mode="r:gz") as tar:
        for member in tar.getmembers():
            target = (output / member.name).resolve()
            if not target.is_relative_to(output.resolve()) or not member.isfile():
                raise ValueError("Unsafe state archive")
        tar.extractall(output, filter="data")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["seal", "unseal"])
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    secret = os.getenv("GEMINI_API_KEY")
    if not secret:
        raise SystemExit("GEMINI_API_KEY missing; refusing plaintext state persistence")
    try:
        (seal if args.mode == "seal" else unseal)(args.source, args.output, secret)
    except Exception:
        raise SystemExit("State encryption/decryption failed. Stop; do not reset history or quota. Check key rotation and artifact integrity.") from None
