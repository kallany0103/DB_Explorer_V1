"""Centralized loguru setup with stdlib interception and credential redaction."""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import Any

from loguru import logger

from utils.app_paths import get_user_log_dir

_SECRET_PATTERN = re.compile(
    r"(?i)((?:[\"']?\b(?:password|passwd|pwd|api_key|client_secret|access_token|refresh_token|secret|token)\b[\"']?)\s*[:=]\s*|Bearer\s+)([^\s,;\"']+)"
)


def redact_secrets(text: str) -> str:
    """Mask common credential/token patterns before writing log output."""
    if not text:
        return text
    return _SECRET_PATTERN.sub(r"\1***", text)


def _patch_record(record: dict[str, Any]) -> None:
    record["message"] = redact_secrets(str(record.get("message", "")))


class _InterceptHandler(logging.Handler):
    """Forward stdlib logging records into loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame, depth = sys._getframe(6), 6
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(
            level, redact_secrets(record.getMessage())
        )


def setup_logging(log_dir: Path | None = None, level: str = "INFO") -> Path:
    """Configure rotating log files in *log_dir* and intercept stdlib logging."""
    target_dir = Path(log_dir) if log_dir is not None else get_user_log_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "usql_client.log"

    logger.remove()
    logger.configure(patcher=_patch_record)

    # diagnose=False prevents local variable values (e.g. passwords) in tracebacks
    logger.add(
        str(log_file),
        level=level,
        rotation="5 MB",
        retention=5,
        compression="zip",
        encoding="utf-8",
        enqueue=True,
        backtrace=True,
        diagnose=False,
        format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level:<8} | {name}:{function}:{line} | {message}",
    )

    if sys.stderr is not None:
        logger.add(
            sys.stderr,
            level=level,
            backtrace=False,
            diagnose=False,
            format="{time:HH:mm:ss} | {level:<8} | {name} | {message}",
        )

    logging.basicConfig(handlers=[_InterceptHandler()], level=0, force=True)
    return log_file
