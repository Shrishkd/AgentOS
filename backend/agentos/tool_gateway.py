"""Authorize a pinned tool at dispatch and execute only its deployed implementation."""
import ast
import asyncio
import hashlib
import json
import math
import operator
import sqlite3
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError
from sqlalchemy import text

from . import mcp_client, sample_database, tool_egress, vault
from .providers import ModelFailure, compact
from .scheduler import ApprovalNeeded


def digest(tenant, run, step, version, arguments):
    # Arguments are validated JSON with ASCII keys. Built-in protected schemas hold only strings
    # and lists, where compact sorted UTF-8 JSON is RFC 8785 canonical JSON. HTTP tools may also
    # hold numbers and booleans; every digest is computed here, so the encoding stays stable.
    document = {"tenant_id": str(tenant), "run_id": str(run), "step_id": str(step),
                "tool_version_id": str(version), "arguments": arguments}
    return hashlib.sha256(json.dumps(document, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


async def authorize(db, claim, row, tool, action):
    if row["request"] != action.model_dump():
        raise ModelFailure("inconsistent_step_history")
    try:
        args = tool.inputs.model_validate(action.arguments)
    except ValidationError:
        raise ModelFailure("invalid_tool_arguments") from None
    if tool.name == "http_get":
        tool_egress.destination(args.url, "www.rfc-editor.org")
    if tool.http is not None:
        # Refuse an unusable call before anyone is asked to approve it.
        tool_egress.allowed(tool.http.host)
        tool.http.request(args.model_dump())
    if tool.mcp is not None:
        tool_egress.allowed(tool.mcp.host)
        mcp_client.param_headers(tool.inputs.model_json_schema(), args.model_dump())
    if tool.risk != "high":
        return args
    values = args.model_dump()
    key = digest(claim.tenant, claim.run, row["id"], row["tool_version_id"], values)
    params = {"tenant": claim.tenant, "run": claim.run, "step": row["id"], "tool": row["tool_version_id"],
              "name": tool.name, "args": compact(values), "digest": key, "risk": tool.risk}
    approval = (await db.execute(text("""SELECT status,arguments,action_digest,tool_version_id,
        expires_at<=clock_timestamp() AS expired FROM approvals WHERE tenant_id=:tenant AND run_id=:run
        AND step_id=:step"""), params)).mappings().one_or_none()
    if approval is None:
        await db.execute(text("""INSERT INTO approvals(tenant_id,run_id,step_id,tool_version_id,tool_name,
            arguments,action_digest,risk,expires_at,wait_seq) SELECT :tenant,:run,:step,:tool,:name,
            CAST(:args AS jsonb),:digest,:risk,least(deadline_at,clock_timestamp()+interval '15 minutes'),revision+1
            FROM runs WHERE id=:run"""), params)
        raise ApprovalNeeded()
    if approval["expired"]:
        raise ModelFailure("approval_expired")
    if (approval["status"] != "approved" or approval["action_digest"] != key
            or approval["arguments"] != values or approval["tool_version_id"] != row["tool_version_id"]):
        raise ModelFailure("approval_mismatch")
    return args


async def credential(db, claim, tool, key_file):
    """Open the workspace secret an HTTP or MCP tool sends. The value stays in memory for this call only."""
    auth = tool.http.auth if tool.http is not None else tool.mcp.auth if tool.mcp is not None else None
    return None if auth is None else await open_secret(db, claim.tenant, auth.secret, key_file)


async def open_secret(db, tenant, name, key_file) -> str:
    sealed = await db.scalar(text("SELECT ciphertext FROM workspace_secrets WHERE tenant_id=:tenant AND name=:name"),
                             {"tenant": tenant, "name": name})
    if sealed is None:
        raise ModelFailure("tool_secret_missing")
    try:
        return vault.unseal(vault.private_key(key_file.read_bytes()), bytes(sealed), vault.context(tenant, name))
    except (AttributeError, OSError, ValueError):
        raise ModelFailure("tool_secret_unreadable") from None


OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def calculate(expression):
    def value(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            number = node.value
        elif isinstance(node, ast.UnaryOp) and type(node.op) in (ast.USub, ast.UAdd):
            number = value(node.operand)
            if isinstance(node.op, ast.USub):
                number = -number
        elif isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            number = OPERATORS[type(node.op)](value(node.left), value(node.right))
        else:
            raise ValueError()
        if not math.isfinite(number) or abs(number) > 10**15:
            raise ValueError()
        return number
    try:
        tree = ast.parse(expression, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 64:
            raise ValueError()
        return {"value": value(tree.body)}
    except (SyntaxError, ValueError, ArithmeticError, RecursionError):
        raise ModelFailure("invalid_expression") from None


async def text_length(operation_id, args):
    return {"length": len(args.text)}


def current_time(args, now=None):
    now = now or datetime.now(UTC)
    try:
        zone = ZoneInfo(args.timezone) if args.timezone else UTC
    except (ZoneInfoNotFoundError, ValueError):
        raise ModelFailure("unknown_timezone") from None
    local = now.astimezone(zone)
    return {"utc": now.isoformat(timespec="seconds"), "local": local.isoformat(timespec="seconds"),
            "timezone": args.timezone or "UTC", "weekday": local.strftime("%A")}


def bounded(tool, result):
    if len(compact(result).encode()) > tool.output_bytes:
        raise ModelFailure("tool_output_too_large")
    return result


async def save_report(db, claim, step_id, args):
    # Check the exact approved document and both deadlines at the write itself.
    result = await db.execute(text("""INSERT INTO tool_reports(id,tenant_id,run_id,document)
        SELECT a.step_id,a.tenant_id,a.run_id,a.arguments FROM approvals a JOIN runs r ON r.id=a.run_id
        WHERE a.step_id=:id AND a.tenant_id=:tenant AND a.run_id=:run AND a.status='approved'
        AND a.arguments=CAST(:doc AS jsonb) AND a.expires_at>clock_timestamp()
        AND r.status='RUNNING' AND r.deadline_at>clock_timestamp() RETURNING id"""),
        {"id": step_id, "tenant": claim.tenant, "run": claim.run, "doc": args.model_dump_json()})
    if result.scalar_one_or_none() is None:
        raise ModelFailure("approval_expired")
    return {"report_id": str(step_id), "title": args.title}


async def read_tool(tool, step_id, args, credential=None):
    try:
        async with asyncio.timeout(tool.timeout):
            if tool.http is not None:
                result = await tool_egress.call(tool.http, args, tool.output_bytes, step_id, credential)
            elif tool.mcp is not None:
                result = await mcp_client.call_tool(tool.mcp, tool.inputs.model_json_schema(), args.model_dump(),
                                                    tool.output_bytes, tool.timeout, credential)
            elif tool.name == "text_length":
                result = await text_length(step_id, args)
            elif tool.name == "calculator":
                result = calculate(args.expression)
            elif tool.name == "current_time":
                result = current_time(args)
            elif tool.name == "wikipedia_summary":
                result = await tool_egress.summary(args.title)
            elif tool.name == "inventory_lookup":
                result = await asyncio.to_thread(sample_database.lookup, args)
            elif tool.name == "web_search":
                result = await tool_egress.search(args.query)
            elif tool.name == "http_get":
                result = {"text": await tool_egress.fetch(args.url, "www.rfc-editor.org", tool.output_bytes)}
            else:
                raise ModelFailure("tool_not_permitted")
            return bounded(tool, result)
    except TimeoutError:
        raise ModelFailure("tool_timeout") from None
    except sqlite3.Error:
        raise ModelFailure("tool_storage_unavailable") from None
