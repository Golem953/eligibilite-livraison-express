"""Logs structurés en JSON, une ligne par événement (ADR-0010).

Chaque ligne porte l'horodatage, le service, le niveau, le logger, le message et,
quand la ligne est écrite pendant une trace, son `trace_id` et son `span_id` : depuis
Kibana, on retrouve la trace correspondante dans Jaeger (ADR-0009), et inversement.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from opentelemetry import trace


class JsonLogFormatter(logging.Formatter):
    """Formate un enregistrement de log en une ligne JSON, lisible par Logstash."""

    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "service": self.service,
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        context = trace.get_current_span().get_span_context()
        if context.is_valid:
            entry["trace_id"] = format(context.trace_id, "032x")
            entry["span_id"] = format(context.span_id, "016x")
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)
