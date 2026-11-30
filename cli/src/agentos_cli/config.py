"""Where the CLI keeps its login: one JSON file readable only by you.

Flags win over environment variables (AGENTOS_URL, AGENTOS_TENANT, AGENTOS_TOKEN), which win over the
saved file, so CI can use the environment and never write a token to disk.
"""
import base64
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:8080"


def config_path() -> Path:
    if os.environ.get("AGENTOS_CONFIG"):
        return Path(os.environ["AGENTOS_CONFIG"])
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "AgentOS" / "cli.json"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "agentos" / "cli.json"


@dataclass
class Profile:
    url: str = DEFAULT_URL
    tenant: str = ""
    token: str = ""


def load(url: str | None = None, tenant: str | None = None) -> Profile:
    saved = {}
    path = config_path()
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
    return Profile(url or os.environ.get("AGENTOS_URL") or saved.get("url") or DEFAULT_URL,
                   tenant or os.environ.get("AGENTOS_TENANT") or saved.get("tenant") or "",
                   os.environ.get("AGENTOS_TOKEN") or saved.get("token") or "")


def save(profile: Profile) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps({"url": profile.url, "tenant": profile.tenant, "token": profile.token}, indent=2).encode()
    temporary = path.with_suffix(".tmp")
    # Created private, so the token is never readable by other users, even briefly.
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as file:
        file.write(data)
    temporary.replace(path)
    return path


def forget() -> bool:
    path = config_path()
    if path.exists():
        path.unlink()
        return True
    return False


def token_expiry(token: str) -> datetime | None:
    """The token's exp claim, read without verification: the API verifies tokens, this only informs."""
    try:
        part = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return datetime.fromtimestamp(claims["exp"], UTC)
    except (IndexError, ValueError, KeyError, TypeError):
        return None
