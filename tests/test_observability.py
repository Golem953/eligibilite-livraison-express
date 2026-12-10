"""Télémétrie envoyée à Traceway : traces (ADR-0009), logs (ADR-0010), métriques (ADR-0008),
et dérive des données (ADR-0011)."""

import logging
from dataclasses import asdict
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from opentelemetry import metrics, trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import InMemoryLogExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.api.app import create_app
from app.core.learning.data_drift import STRONG_DRIFT, population_stability_index
from app.core.learning.ml_predict import MLPredict
from app.infrastructure.implementation.rabbitmq_express_publisher import express_message
from app.infrastructure.implementation.telemetry import inject_context, tracer
from app.logistician.express_order_consumer import ExpressOrderConsumer

_EXPORTER = InMemorySpanExporter()
_LOGS = InMemoryLogExporter()
_METRICS = InMemoryMetricReader()


@pytest.fixture(scope="module", autouse=True)
def recorded_telemetry():
    """Traces, logs et métriques gardés en mémoire au lieu d'être envoyés à Traceway."""
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
    trace.set_tracer_provider(tracer_provider)  # une seule fois par processus
    metrics.set_meter_provider(MeterProvider(metric_readers=[_METRICS]))
    logger_provider = LoggerProvider()
    logger_provider.add_log_record_processor(SimpleLogRecordProcessor(_LOGS))
    set_logger_provider(logger_provider)
    handler = LoggingHandler(logger_provider=logger_provider)
    logging.getLogger("app").addHandler(handler)
    yield
    logging.getLogger("app").removeHandler(handler)


@pytest.fixture(autouse=True)
def empty_exporters():
    _EXPORTER.clear()
    _LOGS.clear()


def metric_points(name: str) -> list:
    """Points de la métrique `name` relevés depuis le début du processus."""
    data = _METRICS.get_metrics_data()
    return [
        point
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == name
        for point in metric.data.data_points
    ]


# --- Dérive des données (ADR-0011) ---


def test_same_distribution_has_no_drift():
    rng = np.random.default_rng(0)
    reference = pd.Series(rng.normal(10, 2, 5000))

    assert population_stability_index(reference, pd.Series(rng.normal(10, 2, 5000))) < 0.05


def test_shifted_distribution_is_a_strong_drift():
    rng = np.random.default_rng(0)
    reference = pd.Series(rng.normal(10, 2, 5000))

    assert population_stability_index(reference, pd.Series(rng.normal(14, 2, 5000))) > STRONG_DRIFT


def test_new_category_counts_as_drift():
    reference = pd.Series(["clear"] * 90 + ["rain"] * 10)
    current = pd.Series(["clear"] * 50 + ["snow"] * 50)

    assert population_stability_index(reference, current) > STRONG_DRIFT


def test_constant_or_empty_variable_has_no_drift():
    assert population_stability_index(pd.Series([1] * 50), pd.Series([1] * 50)) == 0.0
    assert population_stability_index(pd.Series([], dtype=float), pd.Series([1.0])) == 0.0


# --- Logs (ADR-0010) et métriques (ADR-0008) envoyés à Traceway ---


def test_log_written_during_a_trace_carries_its_trace_id(settings, fake_model, order):
    """La ligne « Prédiction servie » part vers Traceway rattachée à la trace de /predict."""
    service = MLPredict(fake_model(0.8), threshold=0.5, model_version="test")
    app = create_app(settings.model_copy(update={"api_keys": "cle"}), predict_service=service)
    logging.getLogger("app").setLevel(logging.INFO)

    TestClient(app, headers={"X-API-Key": "cle"}).post("/predict", json=asdict(order))

    [log] = [
        entry.log_record
        for entry in _LOGS.get_finished_logs()
        if str(entry.log_record.body).startswith("Prédiction servie")
    ]
    [prediction] = [s for s in _EXPORTER.get_finished_spans() if s.name == "prédiction"]
    assert log.trace_id == prediction.context.trace_id


def test_business_metrics_are_recorded_by_model_version(settings, fake_model, order):
    service = MLPredict(fake_model(0.8), threshold=0.5, model_version="metriques")
    app = create_app(settings.model_copy(update={"api_keys": "cle"}), predict_service=service)

    TestClient(app, headers={"X-API-Key": "cle"}).post("/predict", json=asdict(order))

    [count] = [
        p
        for p in metric_points("livraison.predictions")
        if p.attributes == {"model_version": "metriques", "decision": "oui"}
    ]
    assert count.value >= 1
    [probability] = [
        p
        for p in metric_points("livraison.prediction.probability")
        if p.attributes == {"model_version": "metriques"}
    ]
    assert probability.count >= 1 and probability.max == pytest.approx(0.8)


# --- Traces de bout en bout (ADR-0009) ---


class FakeChannel:
    def basic_ack(self, tag):
        pass


class FakeConnection:
    def add_callback_threadsafe(self, callback):
        callback()


def test_one_trace_from_predict_to_prepared_order(settings, fake_model, order):
    """/predict, message RabbitMQ, réception et préparation : une seule et même trace."""
    messages = []

    class CapturingPublisher:
        def publish(self, order, prediction):
            with tracer.start_as_current_span("publication commandes_express"):
                messages.append((express_message(order, prediction), inject_context()))

    service = MLPredict(fake_model(0.8), threshold=0.5, model_version="test")
    app = create_app(
        settings.model_copy(update={"api_keys": "cle"}),
        predict_service=service,
        express_publisher=CapturingPublisher(),
    )
    TestClient(app, headers={"X-API-Key": "cle"}).post("/predict", json=asdict(order))

    consumer = ExpressOrderConsumer("amqp://invite:invite@localhost:5672/%2F")
    consumer._connection, consumer._channel = FakeConnection(), FakeChannel()
    body, headers = messages[0]
    consumer.on_message(
        consumer._channel, SimpleNamespace(delivery_tag=1), SimpleNamespace(headers=headers), body
    )
    consumer.mark_prepared(1)

    spans = {span.name: span for span in _EXPORTER.get_finished_spans()}
    expected = {
        "POST /predict",
        "prédiction",
        "publication commandes_express",
        "réception commandes_express",
        "commande préparée",
    }
    assert expected <= set(spans)
    assert len({spans[name].context.trace_id for name in expected}) == 1
    assert spans["prédiction"].attributes["order_id"] == order.order_id


def test_api_continues_a_trace_started_by_the_client(settings, fake_model, order):
    traceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    service = MLPredict(fake_model(0.2), threshold=0.5, model_version="test")
    app = create_app(settings.model_copy(update={"api_keys": "cle"}), predict_service=service)

    TestClient(app).post(
        "/predict", json=asdict(order), headers={"X-API-Key": "cle", "traceparent": traceparent}
    )

    [server] = [span for span in _EXPORTER.get_finished_spans() if span.name == "POST /predict"]
    assert format(server.context.trace_id, "032x") == "0af7651916cd43dd8448eb211c80319c"
