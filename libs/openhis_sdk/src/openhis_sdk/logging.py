"""
Structured JSON logging setup for OpenHIS services.

Call ``configure()`` once at startup (before ``app = FastAPI(...)``).
Falls back to standard text logging if python-json-logger is not installed.

Environment:
  LOG_LEVEL  — default INFO
  LOG_FORMAT — "json" (default) or "text"

Usage:
    from openhis_sdk.logging import configure
    configure("my-service")
"""
import logging
import os
import re

# The address of a request, and what follows its "?": who is searched (DEF-131). In JSON,
# "é" is \u00e9.
_QUERY = re.compile(r"""(/[^\s?"'\\]*)\?(?=[^\s"]*=)(?:[^\s"\\]|\\u[0-9a-f]{4})*""")


def _without_queries(formatter: logging.Formatter) -> logging.Formatter:
    write = formatter.format
    formatter.format = lambda record: _QUERY.sub(r"\1", write(record))
    return formatter


def configure(service_name: str = "") -> None:
    """
    Configure root logger for structured output.

    In production (LOG_FORMAT=json) emits JSON lines via pythonjsonlogger.
    In development / fallback emits human-readable text.
    What follows the "?" in an address is never written: it may name a patient.
    """
    # uvicorn has its own handlers, and would write the full address of each request.
    for name in ("uvicorn", "uvicorn.access"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    fmt = os.environ.get("LOG_FORMAT", "json").lower()

    if fmt == "json":
        try:
            from pythonjsonlogger.json import JsonFormatter
            handler = logging.StreamHandler()
            fields = "%(asctime)s %(levelname)s %(name)s %(message)s"
            handler.setFormatter(_without_queries(JsonFormatter(fields, rename_fields={
                "asctime": "time",
                "levelname": "level",
                "name": "logger",
            })))
            if service_name:
                old_factory = logging.getLogRecordFactory()

                def record_factory(*args, **kwargs):
                    record = old_factory(*args, **kwargs)
                    record.service = service_name
                    return record

                logging.setLogRecordFactory(record_factory)
            logging.basicConfig(level=level, handlers=[handler], force=True)
            return
        except ImportError:
            pass  # fall through to text format

    # Text fallback
    handler = logging.StreamHandler()
    handler.setFormatter(_without_queries(logging.Formatter(
        "%(asctime)s  %(levelname)-7s  %(name)s — %(message)s")))
    logging.basicConfig(level=level, handlers=[handler], force=True)


# Backwards-compat alias
configure_logging = configure
