"""Workspace secrets sealed to the workers' public key: round trips, binding, tampering and key files."""
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agentos import vault


@pytest.fixture
def pair():
    private = X25519PrivateKey.generate()
    return private, private.public_key()


def test_a_sealed_secret_opens_only_with_the_private_key_and_its_context(pair):
    private, public = pair
    tenant = uuid4()
    blob = vault.seal(public, "sk-live-1234", vault.context(tenant, "weather_key"))
    assert b"sk-live-1234" not in blob and blob[:1] == vault.FORMAT
    assert vault.unseal(private, blob, vault.context(tenant, "weather_key")) == "sk-live-1234"
    # Sealing twice gives different ciphertexts.
    assert blob != vault.seal(public, "sk-live-1234", vault.context(tenant, "weather_key"))
    for other in (vault.context(uuid4(), "weather_key"), vault.context(tenant, "other_key")):
        with pytest.raises(ValueError):
            vault.unseal(private, blob, other)
    with pytest.raises(ValueError):
        vault.unseal(X25519PrivateKey.generate(), blob, vault.context(tenant, "weather_key"))


@pytest.mark.parametrize("change", ["format", "truncate", "flip"])
def test_malformed_or_tampered_ciphertexts_are_refused(pair, change):
    private, public = pair
    blob = bytearray(vault.seal(public, "value", b"t/n"))
    if change == "format":
        blob[0] = 2
    elif change == "truncate":
        blob = blob[:40]
    else:
        blob[-1] ^= 1
    with pytest.raises(ValueError):
        vault.unseal(private, bytes(blob), b"t/n")


def test_generated_keys_are_kept_and_checked(tmp_path):
    private, public = tmp_path / "workspace-secrets.key", tmp_path / "workspace-secrets.pub"
    first = vault.generate(private, public, owner=None)
    key = private.read_bytes()
    public.unlink()
    assert vault.generate(private, public, owner=None) == first and private.read_bytes() == key
    assert vault.check(private, public) == first == vault.key_id(vault.public_key(public.read_bytes()))
    other = tmp_path / "other.pub"
    other.write_bytes(vault.public_pem(X25519PrivateKey.generate().public_key()))
    with pytest.raises(ValueError, match="does not match"):
        vault.check(private, other)
    blob = vault.seal(vault.public_key(public.read_bytes()), "value", b"c")
    assert vault.unseal(vault.private_key(key), blob, b"c") == "value"


def test_keys_of_another_type_are_refused(tmp_path):
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.hazmat.primitives import serialization
    signing = ed25519.Ed25519PrivateKey.generate()
    with pytest.raises(ValueError, match="X25519"):
        vault.public_key(signing.public_key().public_bytes(serialization.Encoding.PEM,
                                                           serialization.PublicFormat.SubjectPublicKeyInfo))
    with pytest.raises(ValueError, match="X25519"):
        vault.private_key(signing.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()))
