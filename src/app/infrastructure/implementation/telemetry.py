"""Télémétrie OpenTelemetry envoyée à Traceway : traces, logs et métriques (ADR-0008 à 0011).

Chaque processus (API, logisticien, entraînement) appelle `configure_telemetry` au
démarrage. L'adresse et le jeton du projet Traceway viennent des variables standard
d'OpenTelemetry, lues par les exportateurs eux-mêmes :

    OTEL_EXPORTER_OTLP_ENDPOINT=http://traceway/api/otel
    OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer%20<jeton du projet>

Sans `OTEL_EXPORTER_OTLP_ENDPOINT` (tests, dev par défaut), rien n'est envoyé : traces,
métriques et logs restent les objets vides de l'API OpenTelemetry, sans coût.

Le contexte de trace voyage dans les en-têtes des messages RabbitMQ (`inject_context`
côté publieur, `extract_context` côté consommateur) : une commande se suit de `/predict`
jusqu'à l'interface du logisticien dans une seule trace.
"""

from __future__ import annotations

import logging
import os

from opentelemetry import metrics, propagate, trace

tracer = trace.get_tracer("livraison_express")
meter = metrics.get_meter("livraison_express")

# Les métriques partent toutes les 15 secondes, comme l'intervalle habituel de collecte.
METRICS_INTERVAL_MS = 15_000


def configure_telemetry(service_name: str) -> None:
    """Exporte traces, métriques et logs en OTLP/HTTP, si `OTEL_EXPORTER_OTLP_ENDPOINT` est fixé."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry._logs import set_logger_provider
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create({"service.name": service_name})

    # Envois par lots, dans des threads : une requête n'attend jamais Traceway.
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer_provider)

    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(), export_interval_millis=METRICS_INTERVAL_MS
    )
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))

    # Chaque ligne de log part aussi vers Traceway, avec le trace_id du span en cours.
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    set_logger_provider(logger_provider)
    logging.getLogger().addHandler(LoggingHandler(logger_provider=logger_provider))


def shutdown_telemetry() -> None:
    """Envoie les traces, métriques et logs en attente. Sans effet si rien n'est configuré."""
    from opentelemetry._logs import get_logger_provider

    for provider in (
        trace.get_tracer_provider(),
        metrics.get_meter_provider(),
        get_logger_provider(),
    ):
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
