"""Observabilité : traces (ADR-0009), logs JSON (ADR-0010), dérive des données (ADR-0011)."""

import json
import logging
from dataclasses import asdict
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.api.app import create_app
from app.core.learning.data_drift import STRONG_DRIFT, population_stability_index
from app.core.learning.ml_predict import MLPredict
from app.infrastructure.implementation.json_log_formatter import JsonLogFormatter
from app.infrastructure.implementation.rabbitmq_express_publisher import express_message
from app.infrastructure.implementation.tracing import inject_context, tracer
from app.logistician.express_order_consumer import ExpressOrderConsumer

_EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def recorded_spans():
    """Les spans de ces tests sont gardés en mémoire au lieu d'être envoyés à Jaeger."""
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
    trace.set_tracer_provider(provider)  # une seule fois par processus
    yield _EXPORTER


@pytest.fixture(autouse=True)
def empty_exporter():
    _EXPORTER.clear()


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


# --- Logs JSON (ADR-0010) ---


def record(message: str) -> logging.LogRecord:
    return logging.LogRecord("app.api", logging.INFO, __file__, 1, message, None, None)


def test_json_log_has_the_course_fields():
    line = json.loads(JsonLogFormatter("api").format(record("Prédiction servie")))

    assert {"timestamp", "service", "level", "logger", "message"} <= set(line)
    assert (line["service"], line["level"], line["message"]) == ("api", "INFO", "Prédiction servie")
    assert "trace_id" not in line  # hors d'une trace


def test_json_log_written_during_a_trace_carries_its_ids():
    with tracer.start_as_current_span("requête") as span:
        line = json.loads(JsonLogFormatter("api").format(record("dans la trace")))

    assert line["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert line["span_id"] == format(span.get_span_context().span_id, "016x")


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
