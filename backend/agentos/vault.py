"""Workspace secrets sealed to the workers' X25519 public key.

The API holds only the public key, so it can store a secret but never read one back. Workers hold the
private key and open a secret only while they send the tool call that uses it. Each ciphertext is bound
to its tenant and secret name, so a ciphertext copied to another tenant or name does not open.

Format: version byte, ephemeral X25519 public key (32 bytes), AES-GCM nonce (12 bytes), ciphertext and tag.

    python -m agentos.vault generate PRIVATE PUBLIC   Create the key pair once; later runs keep it
    python -m agentos.vault check PRIVATE PUBLIC      Verify that the two files belong together
"""
import argparse
import hashlib
import os
from functools import lru_cache
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

FORMAT = b"\x01"
INFO = b"agentos workspace secret v1"
EPHEMERAL, NONCE, TAG = 32, 12, 16
# The API and worker containers run as this user and must be able to read their key file.
SERVICE_UID = 65532


def raw(public: X25519PublicKey) -> bytes:
    return public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def key_id(public: X25519PublicKey) -> str:
    """A short, stable name for a key pair, stored next to each ciphertext."""
    return hashlib.sha256(raw(public)).hexdigest()[:16]


def context(tenant, name: str) -> bytes:
    return f"{tenant}/{name}".encode()


def _key(shared: bytes, ephemeral: bytes, recipient: bytes) -> bytes:
    return HKDF(hashes.SHA256(), 32, salt=ephemeral + recipient, info=INFO).derive(shared)


def seal(public: X25519PublicKey, plaintext: str, aad: bytes) -> bytes:
    ephemeral = X25519PrivateKey.generate()
    sender = raw(ephemeral.public_key())
    key = _key(ephemeral.exchange(public), sender, raw(public))
    nonce = os.urandom(NONCE)
    return FORMAT + sender + nonce + AESGCM(key).encrypt(nonce, plaintext.encode(), aad)


def unseal(private: X25519PrivateKey, blob: bytes, aad: bytes) -> str:
    """The plaintext, or ValueError when the blob is malformed, tampered or sealed for something else."""
    if len(blob) < 1 + EPHEMERAL + NONCE + TAG or blob[:1] != FORMAT:
        raise ValueError("Unsupported secret format")
    sender, nonce, body = blob[1:1 + EPHEMERAL], blob[1 + EPHEMERAL:1 + EPHEMERAL + NONCE], blob[1 + EPHEMERAL + NONCE:]
    try:
        key = _key(private.exchange(X25519PublicKey.from_public_bytes(sender)), sender, raw(private.public_key()))
        return AESGCM(key).decrypt(nonce, body, aad).decode()
    except (InvalidTag, UnicodeDecodeError) as exc:
        raise ValueError("The secret cannot be opened with this key") from exc


@lru_cache(maxsize=2)
def public_key(pem: bytes) -> X25519PublicKey:
    key = serialization.load_pem_public_key(pem)
    if not isinstance(key, X25519PublicKey):
        raise ValueError("Expected an X25519 public key")
    return key


@lru_cache(maxsize=2)
def private_key(pem: bytes) -> X25519PrivateKey:
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, X25519PrivateKey):
        raise ValueError("Expected an X25519 private key")
    return key


def public_pem(public: X25519PublicKey) -> bytes:
    return public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


def write_atomic(path: Path, data: bytes, mode: int, owner: int | None) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    # The file is private from creation, then gets its final mode and owner before any data is written.
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as file:
        if hasattr(os, "fchmod"):
            os.fchmod(file.fileno(), mode)
        if owner is not None:
            os.fchown(file.fileno(), owner, owner)
        file.write(data)
    temporary.replace(path)


def generate(private_path: Path, public_path: Path, owner: int | None = SERVICE_UID) -> str:
    """Create the key pair if it is missing and always rewrite the matching public key. Returns the key ID."""
    if private_path.exists():
        private = private_key(private_path.read_bytes())
    else:
        private = X25519PrivateKey.generate()
        write_atomic(private_path, private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()), 0o400, owner)
    write_atomic(public_path, public_pem(private.public_key()), 0o444, owner)
    return key_id(private.public_key())


def check(private_path: Path, public_path: Path) -> str:
    private = private_key(private_path.read_bytes())
    public = public_key(public_path.read_bytes())
    if raw(private.public_key()) != raw(public):
        raise ValueError("The workspace secret public key does not match the private key")
    return key_id(public)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["generate", "check"])
    parser.add_argument("private", type=Path)
    parser.add_argument("public", type=Path)
    args = parser.parse_args()
    try:
        identifier = (generate if args.command == "generate" else check)(args.private, args.public)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Workspace secret keys: {exc}") from None
    print(f"Workspace secret key {identifier} is ready.")
