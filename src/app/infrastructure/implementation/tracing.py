"""Traces distribuées avec OpenTelemetry, envoyées à Jaeger (ADR-0009).

Chaque processus (API, logisticien, entraînement) appelle `configure_tracing` au
démarrage. Sans `OTEL_EXPORTER_OTLP_ENDPOINT` (tests, dev sans Jaeger), rien n'est
envoyé : les spans restent des objets vides de l'API OpenTelemetry, sans coût.

Le contexte de trace voyage dans les en-têtes des messages RabbitMQ (`inject` côté
publieur, `extract` côté consommateur) : une commande se suit de `/predict` jusqu'à
l'interface du logisticien dans une seule trace.
"""

from __future__ import annotations

import os

from opentelemetry import propagate, trace

tracer = trace.get_tracer("livraison_express")


def configure_tracing(service_name: str) -> None:
    """Exporte les spans en OTLP/HTTP vers `OTEL_EXPORTER_OTLP_ENDPOINT`, s'il est fixé."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    # Envoi par lots, dans un thread : une requête n'attend jamais Jaeger.
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


def shutdown_tracing() -> None:
    """Envoie les spans en attente et arrête l'export. Sans effet si rien n'est configuré."""
    provider = trace.get_tracer_provider()
    if hasattr(provider, "shutdown"):
        provider.shutdown()


def inject_context() -> dict[str, str]:
    """En-têtes `traceparent` du span courant, à joindre à un message."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


def extract_context(headers: dict | None):
    """Contexte de trace reçu dans les en-têtes d'un message ou d'une requête."""
    return propagate.extract(headers or {})
