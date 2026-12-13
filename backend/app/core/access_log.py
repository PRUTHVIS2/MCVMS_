"""Keep plate texts and login tokens out of the web server log.

WHY: the server logs the full address of every request, so a plate search would write the plate into the log (plates
are personal data and are never logged above DEBUG), and clip links carry a login token. If such a value still shows
up in the log, check that the logger that wrote it is in `LOGGERS`.
"""

import logging
import re

LOGGERS = ("uvicorn.access", "uvicorn.error")  # HTTP requests; WebSocket connections
_SECRET = re.compile(r"([?&](?:plate|token)=)[^&\s\"]*", re.IGNORECASE)


class RedactQuery(logging.Filter):
    """Replaces the values of sensitive query parameters in the arguments of a log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_SECRET.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        return True


def install() -> None:
    """Add the filter to the web server loggers once."""
    for name in LOGGERS:
        target = logging.getLogger(name)
        if not any(isinstance(f, RedactQuery) for f in target.filters):
            target.addFilter(RedactQuery())
