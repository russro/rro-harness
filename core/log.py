"""loguru setup: one rotating file per component under log_dir, plus stderr.

Every record passes through `_redact` first, so the Telegram bot token (which httpx puts
in exception messages via the request URL) and the bridge bearer never reach a sink.
"""

from __future__ import annotations

import os
import re
import sys
import traceback

from loguru import logger

from core import config

_configured: set[str] = set()

_BOT_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[^\s'\"]+")
_SLACK_TOKEN_RE = re.compile(r"\bx(?:ox[a-z]|app)-[A-Za-z0-9-]{8,}")
_SECRET_VARS = ("TELEGRAM_TOKEN", "BRIDGE_TOKEN", "DISCORD_TOKEN", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")
REDACTED = "<redacted>"

_STDERR_FMT = "[{extra[component]}] {message}"
_FILE_FMT = "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function}:{line} - {message}"


def redact(text: str) -> str:
    """Strip bot tokens, bearer values and the literal secrets from `text`."""
    text = _BOT_TOKEN_RE.sub(f"bot{REDACTED}", text)
    text = _BEARER_RE.sub(rf"\g<1>{REDACTED}", text)
    text = _SLACK_TOKEN_RE.sub(REDACTED, text)
    for var in _SECRET_VARS:
        if (val := os.environ.get(var)) and len(val) >= 8:
            text = text.replace(val, REDACTED)
    return text


def _patch(record) -> None:
    record["message"] = redact(record["message"])
    exc = record["exception"]
    record["extra"]["exc_text"] = (
        redact("".join(traceback.format_exception(exc.type, exc.value, exc.traceback)))
        if exc else ""
    )


def _formatter(base: str):
    # A callable format replaces loguru's own {exception} rendering (which would bypass
    # the patcher) with the redacted traceback the patcher stored in extra.
    def fmt(record) -> str:
        return base + ("\n{extra[exc_text]}" if record["exception"] else "\n")
    return fmt


def setup(component: str, level: str = "INFO"):
    """Configure loguru for `component` and return the bound logger."""
    if component not in _configured:
        if not _configured:
            logger.remove()
            # Default component so unbound records (core.config's warnings) still format.
            logger.configure(extra={"component": "-"}, patcher=_patch)
            logger.add(sys.stderr, level=level, format=_formatter(_STDERR_FMT), diagnose=False)
        log_dir = config.path("log_dir", "logs")
        config.private_dir(log_dir)
        logger.add(
            log_dir / f"{component}.log",
            level=level,
            format=_formatter(_FILE_FMT),
            diagnose=False,
            rotation="5 MB",
            retention=3,
            filter=lambda r, c=component: r["extra"].get("component") == c,
            # Owner-only even when setup() runs before main() sets the umask.
            opener=lambda path, flags: os.open(path, flags, 0o600),
        )
        _configured.add(component)
    return logger.bind(component=component)
