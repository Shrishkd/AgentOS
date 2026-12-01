"""Local Compose operator commands for provisioning membership and issuing development tokens."""

import argparse
import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from .config import DatabaseSettings
from .providers import TOOL_DEFINITION, compact
from .tool_catalog import CATALOG

LOCAL_ISSUER = "urn:agentos:local"
TOKEN_MINUTES = "AGENTOS_LOCAL_TOKEN_MINUTES"


def write_atomic(path: Path, data: bytes, mode: int) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("wb") as file:
        os.fchmod(file.fileno(), mode)
        file.write(data)
    temporary.replace(path)


def token_expiry(now: datetime, environ=os.environ) -> datetime:
    """When a local token issued now expires: after AGENTOS_LOCAL_TOKEN_MINUTES, or 30 minutes when that is
    unset or empty. 480 gives eight-hour tokens."""
    try:
        minutes = int(environ.get(TOKEN_MINUTES) or "30")
        if minutes < 1:
            raise ValueError
        return now + timedelta(minutes=minutes)
    except (ValueError, OverflowError):
        raise SystemExit(f"{TOKEN_MINUTES} must be a positive whole number of minutes within the supported date "
                         "range.") from None


def issue_token(subject: str) -> str:
    import fcntl  # Linux only, like the operator's container. Imported here so the module loads anywhere.

    now = datetime.now(UTC)
    expires = token_expiry(now)
    private = Path("/keys/private/issuer.pem")
    public = Path("/keys/public/issuer.pem")
    with private.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if private.exists():
            key = serialization.load_pem_private_key(private.read_bytes(), password=None)
        else:
            key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            write_atomic(private, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                    serialization.NoEncryption()), 0o600)
        write_atomic(public, key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo), 0o644)
    return jwt.encode({"iss": LOCAL_ISSUER, "aud": "agentos-api", "sub": subject,
                       "iat": now, "exp": expires, "jti": str(uuid4())}, key, algorithm="RS256")


async def grant(args: argparse.Namespace) -> None:
    engine = create_async_engine(DatabaseSettings().database_url())
    try:
        async with engine.begin() as db:
            tenant = await db.scalar(text("""INSERT INTO tenants (slug) VALUES (:slug)
                ON CONFLICT (slug) DO UPDATE SET slug=excluded.slug RETURNING id"""), {"slug": args.tenant})
            await db.execute(text("""INSERT INTO users (tenant_id, issuer, subject, role)
                VALUES (:tenant, :issuer, :subject, :role) ON CONFLICT (tenant_id,issuer,subject)
                DO UPDATE SET role=excluded.role, enabled=true, updated_at=now()"""),
                {"tenant": tenant, "issuer": args.issuer, "subject": args.subject, "role": args.role})
        print(tenant)
    finally:
        await engine.dispose()


async def install_tool(slug: str) -> None:
    engine = create_async_engine(DatabaseSettings().database_url())
    try:
        async with engine.begin() as db:
            tenant = await db.scalar(text("SELECT id FROM tenants WHERE slug=:slug FOR UPDATE"), {"slug": slug})
            if tenant is None:
                raise SystemExit("Unknown tenant")
            params = {"tenant": tenant, "definition": compact(TOOL_DEFINITION)}
            await db.execute(text("""INSERT INTO tool_registry(tenant_id,name,version,definition)
                VALUES (:tenant,'text_length',1,CAST(:definition AS jsonb))
                ON CONFLICT(tenant_id,name,version) DO NOTHING"""), params)
            row = (await db.execute(text("""SELECT id,definition FROM tool_registry WHERE tenant_id=:tenant
                AND name='text_length' AND version=1 AND enabled"""), params)).mappings().one_or_none()
            if row is None or not CATALOG["text_length"].matches(row["definition"]):
                raise SystemExit("Existing tool version is disabled or has a conflicting definition")
        print(row["id"])
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    member = commands.add_parser("grant")
    member.add_argument("--tenant", required=True, help="Tenant slug")
    member.add_argument("--issuer", default=LOCAL_ISSUER)
    member.add_argument("--role", required=True, choices=["viewer", "developer", "approver", "admin"])
    member.add_argument("--subject", required=True)
    token = commands.add_parser("token")
    token.add_argument("--subject", required=True)
    fixture = commands.add_parser("install-text-length")
    fixture.add_argument("--tenant", required=True)
    args = parser.parse_args()
    if args.command == "grant":
        asyncio.run(grant(args))
    elif args.command == "install-text-length":
        asyncio.run(install_tool(args.tenant))
    else:
        print(issue_token(args.subject))
