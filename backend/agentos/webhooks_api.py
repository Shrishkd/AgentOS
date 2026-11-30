"""Workspace webhooks: administrators choose a receiver and events, and workers deliver signed events.

The signing secret is returned once, when a webhook is created or its secret is rotated. It is then
sealed to the workers' key, so no endpoint can return it again.
"""
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from pydantic import Field, model_validator
from sqlalchemy import text

from . import vault
from .access import Access
from .config import webhook_hosts
from .contracts import InputModel
from .domain import DomainError, missing
from .queries import Cursor, Limit, one, page
from .secrets_api import current_key_id, sealing_key
from .tools_api import administrator
from .webhooks import EVENTS, TEST_EVENT, HostNotAllowed, new_secret, target

router = APIRouter(prefix="/v1/tenants/{tenant_id}", tags=["Webhooks"])
MAX_WEBHOOKS = 20
Event = Literal["run.succeeded", "run.failed", "run.cancelled", "run.timed_out", "run.waiting_for_approval",
                "budget.threshold_reached", "budget.limit_reached"]
WEBHOOKS = """SELECT t.id,t.url,t.description,t.events,t.include_output,t.enabled,t.disabled_reason,
    t.created_at,t.updated_at,
    (SELECT s.created_at FROM webhook_secrets s WHERE s.webhook_id=t.id AND s.expires_at IS NULL) AS secret_created_at,
    (SELECT coalesce(s.key_id=:key,false) FROM webhook_secrets s WHERE s.webhook_id=t.id AND s.expires_at IS NULL)
        AS secret_current,
    (SELECT max(s.expires_at) FROM webhook_secrets s WHERE s.webhook_id=t.id AND s.expires_at>clock_timestamp())
        AS previous_secret_expires_at,
    (SELECT count(*) FROM webhook_deliveries d WHERE d.tenant_id=t.tenant_id AND d.webhook_id=t.id
        AND d.status='pending') AS pending,
    (SELECT jsonb_build_object('id',d.id,'event',d.event,'status',d.status,'attempts',d.attempts,'error',d.error,
        'response_status',d.response_status,'created_at',d.created_at,'next_attempt_at',d.next_attempt_at)
     FROM webhook_deliveries d WHERE d.tenant_id=t.tenant_id AND d.webhook_id=t.id
     ORDER BY d.created_at DESC,d.id DESC LIMIT 1) AS last_delivery
    FROM webhooks t WHERE t.tenant_id=:tenant"""
DELIVERY_FIELDS = """t.id,t.webhook_id,t.event,t.run_id,t.occurred_at,t.status,t.attempts,t.next_attempt_at,
    t.last_attempt_at,t.response_status,t.error,t.delivered_at,t.created_at"""
DELIVERIES = f"SELECT {DELIVERY_FIELDS} FROM webhook_deliveries t WHERE t.tenant_id=:tenant AND t.webhook_id=:webhook"


def unique_events(events):
    if events is not None and len(set(events)) != len(events):
        raise ValueError("Choose each event once")


class WebhookInput(InputModel):
    url: str = Field(min_length=10, max_length=2048)
    description: str = Field(default="", max_length=200)
    events: list[Event] = Field(min_length=1, max_length=len(EVENTS))
    # Run output can hold anything an agent produced, so it is sent only when asked for.
    include_output: bool = False

    @model_validator(mode="after")
    def valid(self):
        unique_events(self.events)
        return self


class WebhookChange(InputModel):
    url: str | None = Field(default=None, min_length=10, max_length=2048)
    description: str | None = Field(default=None, max_length=200)
    events: list[Event] | None = Field(default=None, min_length=1, max_length=len(EVENTS))
    include_output: bool | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def valid(self):
        unique_events(self.events)
        if not self.model_fields_set:
            raise ValueError("Send at least one field to change")
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Changed fields cannot be null")
        return self


class Rotation(InputModel):
    # By default the old secret keeps signing for 24 hours, so receivers can switch without a gap.
    keep_previous: bool = True


def receiver(url: str) -> None:
    try:
        target(url)
    except HostNotAllowed as exc:
        raise DomainError(422, "webhook_host_not_allowed", f"{exc} is not an allowed webhook host. The operator lists "
                          "allowed hosts in AGENTOS_WEBHOOK_HOSTS and AGENTOS_WEBHOOK_LOCAL_HOSTS.") from None
    except ValueError as exc:
        raise DomainError(422, "invalid_request", str(exc)) from None


async def seal_secret(access, request: Request, webhook_id: UUID) -> str:
    public = sealing_key(request)
    secret = new_secret()
    await access.db.execute(text("""INSERT INTO webhook_secrets(tenant_id,webhook_id,ciphertext,key_id)
        VALUES (:tenant,:webhook,:sealed,:key)"""),
        {"tenant": access.tenant, "webhook": webhook_id, "key": vault.key_id(public),
         "sealed": vault.seal(public, secret, vault.context(access.tenant, f"webhook/{webhook_id}"))})
    return secret


async def webhook(access, request: Request, webhook_id: UUID, lock: bool = False) -> dict:
    return await one(access, WEBHOOKS + " AND t.id=:id" + (" FOR UPDATE OF t" if lock else ""), id=webhook_id,
                     key=current_key_id(request))


@router.get("/webhooks/hosts")
async def hosts(access: Access):
    """Where this deployment may deliver webhooks, and the events a webhook can subscribe to."""
    public, local = webhook_hosts()
    return {"hosts": sorted(public), "local_hosts": sorted(local), "events": list(EVENTS)}


@router.get("/webhooks")
async def list_webhooks(request: Request, access: Access, limit: Limit = 50, cursor: Cursor = None):
    administrator(access)
    return await page(access, WEBHOOKS, "webhooks", limit, cursor, key=current_key_id(request))


@router.get("/webhooks/{webhook_id}")
async def get_webhook(webhook_id: UUID, request: Request, access: Access):
    administrator(access)
    return await webhook(access, request, webhook_id)


@router.post("/webhooks", status_code=201)
async def create(body: WebhookInput, request: Request, access: Access):
    """Create a webhook. The response holds its signing secret, which is never shown again."""
    administrator(access)
    receiver(body.url)
    sealing_key(request)
    await access.db.execute(text("SELECT pg_advisory_xact_lock(hashtext('webhooks:' || :tenant))"),
                            {"tenant": str(access.tenant)})
    count = await access.db.scalar(text("SELECT count(*) FROM webhooks WHERE tenant_id=:tenant"),
                                   {"tenant": access.tenant})
    if count >= MAX_WEBHOOKS:
        raise DomainError(409, "webhook_limit_reached", f"A workspace can have {MAX_WEBHOOKS} webhooks. "
                          "Delete one you no longer use.")
    webhook_id = uuid4()
    await access.db.execute(text("""INSERT INTO webhooks(id,tenant_id,url,description,events,include_output,updated_by)
        VALUES (:id,:tenant,:url,:description,:events,:output,:user)"""),
        {"id": webhook_id, "tenant": access.tenant, "url": body.url, "description": body.description,
         "events": body.events, "output": body.include_output, "user": access.user})
    secret = await seal_secret(access, request, webhook_id)
    await access.audit("webhook.created", webhook_id)
    return {**await webhook(access, request, webhook_id), "secret": secret}


@router.patch("/webhooks/{webhook_id}")
async def change(webhook_id: UUID, body: WebhookChange, request: Request, access: Access):
    """Change the receiver, events or output choice, or pause and resume deliveries."""
    administrator(access)
    if body.url is not None:
        receiver(body.url)
    fields = body.model_dump(exclude_unset=True)
    assignments = ",".join(f"{name}=:{name}" for name in fields)
    # Resuming clears the reason a receiver gave for stopping deliveries.
    reason = ",disabled_reason=NULL" if fields.get("enabled") else ""
    await one(access, f"""UPDATE webhooks SET {assignments}{reason},updated_at=clock_timestamp(),updated_by=:user
        WHERE tenant_id=:tenant AND id=:id RETURNING id""", id=webhook_id, user=access.user, **fields)
    await access.audit("webhook.updated", webhook_id)
    return await webhook(access, request, webhook_id)


@router.delete("/webhooks/{webhook_id}", status_code=204)
async def delete(webhook_id: UUID, access: Access):
    """Stop deliveries and remove the webhook with its delivery history."""
    administrator(access)
    await one(access, "DELETE FROM webhooks WHERE tenant_id=:tenant AND id=:id RETURNING id", id=webhook_id)
    await access.audit("webhook.deleted", webhook_id)
    return Response(status_code=204)


@router.post("/webhooks/{webhook_id}/rotate-secret")
async def rotate(webhook_id: UUID, request: Request, access: Access, body: Rotation | None = None):
    """Issue a new signing secret. The response holds it once. The previous secret keeps signing for
    24 hours unless keep_previous is false, and rotating again ends it at once."""
    administrator(access)
    sealing_key(request)
    await webhook(access, request, webhook_id, lock=True)
    params = {"tenant": access.tenant, "webhook": webhook_id}
    await access.db.execute(text("""DELETE FROM webhook_secrets WHERE tenant_id=:tenant AND webhook_id=:webhook
        AND expires_at IS NOT NULL"""), params)
    keep = body is None or body.keep_previous
    if keep:
        await access.db.execute(text("""UPDATE webhook_secrets SET expires_at=clock_timestamp()+interval '24 hours'
            WHERE tenant_id=:tenant AND webhook_id=:webhook AND expires_at IS NULL"""), params)
    else:
        await access.db.execute(text("""DELETE FROM webhook_secrets WHERE tenant_id=:tenant AND webhook_id=:webhook
            AND expires_at IS NULL"""), params)
    secret = await seal_secret(access, request, webhook_id)
    await access.audit("webhook.secret_rotated", webhook_id)
    return {**await webhook(access, request, webhook_id), "secret": secret}


@router.post("/webhooks/{webhook_id}/test", status_code=202)
async def send_test(webhook_id: UUID, request: Request, access: Access):
    """Queue a webhook.test event. It is sent even while the webhook is paused."""
    administrator(access)
    await webhook(access, request, webhook_id)
    delivery = await access.db.scalar(text("""INSERT INTO webhook_deliveries(tenant_id,webhook_id,event)
        VALUES (:tenant,:webhook,:event) RETURNING id"""),
        {"tenant": access.tenant, "webhook": webhook_id, "event": TEST_EVENT})
    await access.audit("webhook.test_sent", webhook_id)
    return await one(access, DELIVERIES + " AND t.id=:id", webhook=webhook_id, id=delivery)


@router.get("/webhooks/{webhook_id}/deliveries")
async def deliveries(webhook_id: UUID, request: Request, access: Access,
                     status: Literal["pending", "delivered", "failed"] | None = None,
                     limit: Limit = 50, cursor: Cursor = None):
    """Recent deliveries, newest first. Finished deliveries are kept for 30 days."""
    administrator(access)
    await webhook(access, request, webhook_id)
    sql = DELIVERIES + (" AND t.status=:status" if status else "")
    return await page(access, sql, "webhook_deliveries", limit, cursor, webhook=webhook_id,
                      **({"status": status} if status else {}))


@router.get("/webhooks/{webhook_id}/deliveries/{delivery_id}")
async def delivery(webhook_id: UUID, delivery_id: UUID, access: Access):
    """One delivery, with the exact body that was signed and sent once a worker has built it."""
    administrator(access)
    return await one(access, f"SELECT {DELIVERY_FIELDS},t.body FROM webhook_deliveries t WHERE t.tenant_id=:tenant "
                     "AND t.webhook_id=:webhook AND t.id=:id", webhook=webhook_id, id=delivery_id)


@router.post("/webhooks/{webhook_id}/deliveries/{delivery_id}/retry", status_code=202)
async def retry(webhook_id: UUID, delivery_id: UUID, access: Access):
    """Send a finished delivery again with the same webhook-id and body, restarting its retry schedule."""
    administrator(access)
    params = {"tenant": access.tenant, "webhook": webhook_id, "id": delivery_id}
    status = await access.db.scalar(text("""SELECT status FROM webhook_deliveries
        WHERE tenant_id=:tenant AND webhook_id=:webhook AND id=:id FOR UPDATE"""), params)
    if status is None:
        raise missing()
    if status == "pending":
        raise DomainError(409, "delivery_pending", "This delivery is still being sent.")
    await access.db.execute(text("""UPDATE webhook_deliveries SET status='pending',attempts=0,error=NULL,
        next_attempt_at=clock_timestamp(),claim_until=NULL WHERE tenant_id=:tenant AND id=:id"""), params)
    await access.audit("webhook.delivery_retried", delivery_id)
    return await one(access, DELIVERIES + " AND t.id=:id", webhook=webhook_id, id=delivery_id)
