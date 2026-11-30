"""Workspace-defined HTTP tools: a validated definition, its argument model and the request each call sends.

A definition names one HTTPS host and a URL template. Placeholders such as {city} may appear only in
the path and are filled with percent-encoded values, so arguments can never change the host, port or
scheme. GET sends the other arguments as query parameters; POST sends them as a JSON object. A
definition may name a workspace secret to send as a bearer token, a header or a query parameter; it
holds only the secret's name.
"""
import re
from typing import Annotated, Literal, NamedTuple
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from pydantic import Field, create_model, model_validator

from .config import dns_name
from .contracts import InputModel
from .providers import ModelFailure

TOOL_NAME = r"^[a-z][a-z0-9_]{2,47}$"
PARAMETER_NAME = r"^[a-z][a-z0-9_]{0,31}$"
PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
# A parameter may not shadow a pydantic model attribute such as json or schema.
RESERVED = frozenset(name for name in dir(InputModel) if not name.startswith("_"))
MAX_URL = 2048
SECRET_NAME = r"^[a-z][a-z0-9_]{1,63}$"
# Headers that the transport or the tool call itself sets.
TRANSPORT_HEADERS = frozenset({"accept", "accept-encoding", "connection", "content-length", "content-type", "host",
                               "idempotency-key", "keep-alive", "proxy-connection", "te", "trailer",
                               "transfer-encoding", "upgrade", "user-agent"})


class Template(NamedTuple):
    host: str
    path: str
    query: list[tuple[str, str]]
    placeholders: list[str]


def parse_template(url: str) -> Template:
    if not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url) or "\\" in url or "#" in url:
        raise ValueError("The URL must be printable ASCII without spaces, backslashes or a fragment")
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        raise ValueError("The URL has an invalid port") from None
    host = parts.hostname or ""
    if parts.scheme != "https":
        raise ValueError("HTTP tools must use an https:// URL")
    if (parts.username is not None or parts.password is not None or port not in (None, 443)
            or parts.netloc.lower() not in {host, host + ":443"} or not dns_name(host)):
        raise ValueError("The URL must name a DNS host such as api.example.com on port 443, without credentials")
    path = parts.path or "/"
    names = PLACEHOLDER.findall(path)
    rest = PLACEHOLDER.sub("", path)
    if "{" in rest or "}" in rest or "{" in parts.query or "}" in parts.query:
        raise ValueError("Placeholders such as {city} may appear only in the URL path")
    if len(set(names)) != len(names):
        raise ValueError("Each path placeholder may appear only once")
    try:
        query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query))
    except ValueError:
        raise ValueError("The URL query string is malformed") from None
    return Template(host, path, query, names)


class Parameter(InputModel):
    name: str = Field(pattern=PARAMETER_NAME)
    type: Literal["string", "integer", "number", "boolean"] = "string"
    description: str = Field(default="", max_length=200)
    required: bool = True
    choices: list[Annotated[str, Field(min_length=1, max_length=100)]] | None = Field(
        default=None, min_length=1, max_length=20)
    max_length: int = Field(default=256, ge=1, le=2000, strict=True)
    minimum: int | float | None = None
    maximum: int | float | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.name in RESERVED or self.name.startswith("model_"):
            raise ValueError(f"'{self.name}' is a reserved parameter name")
        if self.choices is not None:
            if self.type != "string":
                raise ValueError("Only string parameters can list choices")
            if len(set(self.choices)) != len(self.choices):
                raise ValueError("Choices must be unique")
        if self.type not in ("integer", "number") and (self.minimum is not None or self.maximum is not None):
            raise ValueError("Only integer and number parameters take a minimum or maximum")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("The minimum must not exceed the maximum")
        return self

    def field(self):
        if self.type == "string":
            kind = (Literal[tuple(self.choices)] if self.choices
                    else Annotated[str, Field(min_length=1, max_length=self.max_length)])
        elif self.type == "integer":
            kind = Annotated[int, Field(strict=True, ge=self.minimum, le=self.maximum)]
        elif self.type == "number":
            kind = Annotated[float, Field(strict=True, ge=self.minimum, le=self.maximum)]
        else:
            kind = Annotated[bool, Field(strict=True)]
        return kind, Field(... if self.required else None, description=self.description or None)


class Arguments(InputModel):
    """Models often send null for an optional argument they do not use; treat it as omitted."""

    @model_validator(mode="before")
    @classmethod
    def omit_nulls(cls, value):
        return {k: v for k, v in value.items() if v is not None} if isinstance(value, dict) else value


class Auth(InputModel):
    """How a call sends a workspace secret: as a bearer token, in a named header or as a query parameter."""
    type: Literal["bearer", "header", "query"]
    secret: str = Field(pattern=SECRET_NAME)
    name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @model_validator(mode="after")
    def consistent(self):
        if self.type == "bearer" and self.name is not None:
            raise ValueError("Bearer authentication uses the Authorization header, so leave the name empty")
        if self.type != "bearer" and self.name is None:
            raise ValueError("Header and query authentication need a header or parameter name")
        if self.type == "header" and self.name.lower() in TRANSPORT_HEADERS:
            raise ValueError(f"AgentOS sets the {self.name} header itself; choose another header")
        return self

    def headers(self, credential: str) -> dict[str, str]:
        if self.type == "bearer":
            return {"Authorization": "Bearer " + credential}
        return {self.name: credential} if self.type == "header" else {}


def scalar(value) -> str:
    return ("true" if value else "false") if isinstance(value, bool) else str(value)


class HttpToolInput(InputModel):
    name: str = Field(pattern=TOOL_NAME)
    description: str = Field(min_length=1, max_length=500)
    method: Literal["GET", "POST"] = "GET"
    url: str = Field(min_length=9, max_length=MAX_URL)
    parameters: list[Parameter] = Field(default_factory=list, max_length=16)
    requires_approval: bool = False
    timeout_seconds: int = Field(default=5, ge=1, le=10, strict=True)
    max_output_bytes: int = Field(default=16384, ge=256, le=65536, strict=True)
    auth: Auth | None = None

    @model_validator(mode="after")
    def consistent(self):
        names = [p.name for p in self.parameters]
        if len(set(names)) != len(names):
            raise ValueError("Parameter names must be unique")
        template = parse_template(self.url)
        declared = {p.name: p for p in self.parameters}
        for name in template.placeholders:
            parameter = declared.get(name)
            if parameter is None:
                raise ValueError(f"The URL uses {{{name}}}, which is not a declared parameter")
            if not parameter.required or parameter.type not in ("string", "integer"):
                raise ValueError(f"Path parameter {name} must be a required string or integer")
        fixed = {key for key, _ in template.query}
        if self.method == "GET" and fixed & (set(names) - set(template.placeholders)):
            raise ValueError("A query parameter in the URL has the same name as a tool parameter")
        if self.auth and self.auth.type == "query" and (self.auth.name in fixed or self.auth.name in names):
            raise ValueError("The secret's query parameter has the same name as another parameter")
        return self

    @property
    def host(self) -> str:
        return parse_template(self.url).host

    @property
    def risk(self) -> str:
        # A POST may change something outside AgentOS, so a reviewer always approves it first.
        return "high" if self.requires_approval or self.method == "POST" else "low"

    def arguments(self) -> type[InputModel]:
        return create_model(self.name, __base__=Arguments, **{p.name: p.field() for p in self.parameters})

    def request(self, values: dict, credential: str | None = None) -> tuple[str, dict | None]:
        """The URL and, for POST, the JSON body for validated argument values.

        A query-parameter secret is added only when its value is given, at dispatch.
        """
        template = parse_template(self.url)

        def segment(match):
            text = scalar(values[match.group(1)])
            if text in {".", ".."}:
                raise ModelFailure("invalid_tool_arguments")
            return quote(text, safe="")

        path = PLACEHOLDER.sub(segment, template.path)
        rest = {k: v for k, v in values.items() if k not in template.placeholders and v is not None}
        query, body = list(template.query), None
        if self.method == "GET":
            query += [(key, scalar(value)) for key, value in sorted(rest.items())]
        else:
            body = rest
        if credential is not None and self.auth and self.auth.type == "query":
            query.append((self.auth.name, credential))
        url = urlunsplit(("https", template.host, path, urlencode(query, quote_via=quote), ""))
        if len(url) > MAX_URL:
            raise ModelFailure("invalid_tool_arguments")
        return url, body
