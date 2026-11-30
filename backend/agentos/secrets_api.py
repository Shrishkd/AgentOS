"""Workspace secrets: administrators store them, workers use them, and nobody can read one back."""
from typing import Annotated

from fastapi import APIRouter, Path, Request, Response
from pydantic import Field
from sqlalchemy import text

from . import vault
from .access import Access
from .contracts import InputModel
from .domain import DomainError
from .queries import Cursor, Limit, page

router = APIRouter(prefix="/v1/tenants/{tenant_id}", tags=["Workspace secrets"])
SECRET_NAME = r"^[a-z][a-z0-9_]{1,63}$"
SecretName = Annotated[str, Path(pattern=SECRET_NAME)]
# The tools that send this secret, so administrators can see what a change or deletion affects.
SECRETS = """SELECT t.id,t.name,t.version,t.created_at,t.updated_at,coalesce(t.key_id=:key,false) AS current,
    ARRAY(SELECT DISTINCT r.name FROM tool_registry r WHERE r.tenant_id=t.tenant_id AND r.enabled
          AND r.definition->'http'->'auth'->>'secret'=t.name ORDER BY r.name) AS used_by
    FROM workspace_secrets t WHERE t.tenant_id=:tenant"""


class SecretValue(InputModel):
    # Printable ASCII without surrounding spaces, so the value is always a valid header or query value.
    value: str = Field(min_length=1, max_length=4096, pattern=r"^[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?$")


def administrator(access):
    if access.role != "admin":
        raise DomainError(403, "forbidden", "Tenant administrator access is required.")


def sealing_key(request: Request):
    try:
        return vault.public_key(request.app.state.settings.secrets_public_key_file.read_bytes())
    except (OSError, ValueError):
        raise DomainError(503, "secrets_unavailable", "Workspace secrets are unavailable. The operator must "
                          "provide the workspace secret public key.") from None


def current_key_id(request: Request) -> str | None:
    try:
        return vault.key_id(vault.public_key(request.app.state.settings.secrets_public_key_file.read_bytes()))
    except (OSError, ValueError):
        return None


@router.get("/secrets")
async def list_secrets(request: Request, access: Access, limit: Limit = 50, cursor: Cursor = None):
    """Names and metadata only. A value is never returned once it is saved."""
    return await page(access, SECRETS, "secrets", limit, cursor, key=current_key_id(request))


@router.put("/secrets/{name}")
async def set_secret(name: SecretName, body: SecretValue, request: Request, access: Access, response: Response):
    """Create a secret or replace its value. Replacing increments the version."""
    administrator(access)
    public = sealing_key(request)
    sealed = vault.seal(public, body.value, vault.context(access.tenant, name))
    # The update binds the values again instead of reading EXCLUDED: PostgreSQL would require SELECT
    # on the ciphertext column for that, which the API role deliberately lacks.
    row = (await access.db.execute(text("""INSERT INTO workspace_secrets(tenant_id,name,ciphertext,key_id,updated_by)
        VALUES (:tenant,:name,:sealed,:key,:user) ON CONFLICT (tenant_id,name) DO UPDATE SET
        ciphertext=:sealed,key_id=:key,version=workspace_secrets.version+1,
        updated_at=clock_timestamp(),updated_by=:user RETURNING id,version"""),
        {"tenant": access.tenant, "name": name, "sealed": sealed, "key": vault.key_id(public),
         "user": access.user})).mappings().one()
    await access.audit("secret.set", row["id"])
    response.status_code = 201 if row["version"] == 1 else 200
    return (await access.db.execute(text(SECRETS + " AND t.id=:id"),
                                    {"tenant": access.tenant, "id": row["id"], "key": vault.key_id(public)})
            ).mappings().one()


@router.delete("/secrets/{name}", status_code=204)
async def delete_secret(name: SecretName, access: Access):
    """Tools that use the secret fail with tool_secret_missing until it is set again."""
    administrator(access)
    deleted = await access.db.scalar(text("""DELETE FROM workspace_secrets WHERE tenant_id=:tenant AND name=:name
        RETURNING id"""), {"tenant": access.tenant, "name": name})
    if deleted is None:
        raise DomainError(404, "not_found", "No secret has this name.")
    await access.audit("secret.deleted", deleted)
    return Response(status_code=204)
