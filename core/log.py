"""loguru setup: one rotating file per component under log_dir, plus stderr."""

from __future__ import annotations

import sys

from loguru import logger

from core import config

_configured: set[str] = set()


def setup(component: str, level: str = "INFO"):
    """Configure loguru for `component` and return the bound logger."""
    if component not in _configured:
        if not _configured:
            logger.remove()
            logger.add(sys.stderr, level=level, format="[{extra[component]}] {message}")
        log_dir = config.path("log_dir", "logs")
        log_dir.mkdir(parents=True, exist_ok=True)
        logger.add(
            log_dir / f"{component}.log",
            level=level,
            rotation="5 MB",
            retention=3,
            filter=lambda r, c=component: r["extra"].get("component") == c,
        )
        _configured.add(component)
    return logger.bind(component=component)
