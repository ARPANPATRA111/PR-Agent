"""Process-wide logging setup.

Production logs go to stdout only (Render captures them). JSON output is
allow-listed field by field so message text, transcripts, and record content
can never leak into logs through ``extra=``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from config import settings

ALLOWED_LOG_FIELDS = frozenset(
    {
        "request_id",
        "method",
        "path",
        "status_code",
        "latency_ms",
        "update_id",
        "job_id",
        "delivery_id",
        "owner_id",
        "error_category",
        "transcript_length",
        "attempt",
        "provider_error_code",
        "provider_model",
        "provider_status_code",
        "upload_suffix",
        "voice_stage",
        "exception_type",
        "stage_ms",
        "intent_kinds",
        "prompt_version",
        "fast_path",
    }
)


class SafeJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        for field in ALLOWED_LOG_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_type"] = record.exc_info[0].__name__
        return json.dumps(payload, separators=(",", ":"), default=str)


def setup_logging() -> None:
    formatter: logging.Formatter = (
        SafeJsonFormatter()
        if settings.json_logs
        else logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    if root_logger.handlers:
        return

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    # Hosted containers have ephemeral disks and already capture stdout; a
    # local log file is only useful during development.
    if settings.app_env == "development" and settings.log_file:
        log_path = Path(settings.log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_path)
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
