"""Flux des commandes express par RabbitMQ (ADR-0012) : publieur, consommateur, interface.

Le test de bout en bout tourne si `TEST_RABBITMQ_URL` désigne un serveur RabbitMQ (en CI :
le service RabbitMQ du job). Sans lui, il est sauté.
"""

import json
import os
import time
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pika
import pytest
from fastapi.testclient import TestClient

from app.domain.entities.prediction_entity import PredictionEntity
from app.infrastructure.implementation.rabbitmq_express_publisher import (
    QUEUE_NAME,
    RabbitMqExpressPublisher,
    express_message,
)
from app.logistician.app import create_logistician_app
from app.logistician.express_order_consumer import ExpressOrderConsumer

TEST_RABBITMQ_URL = os.environ.get("TEST_RABBITMQ_URL")


def prediction_for(order) -> PredictionEntity:
    return PredictionEntity(
        express_eligible=True,
        decision="oui",
        probability=0.9,
        model_version="1.0.0",
        prediction_timestamp=datetime.now(timezone.utc).isoformat(),
        order_id=order.order_id,
    )


class FakeChannel:
    def __init__(self):
        self.acked, self.nacked = [], []

    def basic_ack(self, tag):
        self.acked.append(tag)

    def basic_nack(self, tag, requeue):
        self.nacked.append((tag, requeue))


class FakeConnection:
    """Exécute tout de suite ce que Pika ferait exécuter par le thread de la connexion."""

    def add_callback_threadsafe(self, callback):
        callback()


@pytest.fixture
def consumer():
    consumer = ExpressOrderConsumer("amqp://invite:invite@localhost:5672/%2F")
    consumer._connection, consumer._channel = FakeConnection(), FakeChannel()
    return consumer


def deliver(consumer, tag, body):
    consumer.on_message(consumer._channel, SimpleNamespace(delivery_tag=tag), None, body)


def test_message_contains_what_the_logistician_needs(order):
    message = json.loads(express_message(order, prediction_for(order)))

    assert message["order_id"] == order.order_id
    assert message["delivery_zone"] == order.delivery_zone
    assert {"distance_km", "weight_kg", "probability", "prediction_timestamp"} <= set(message)


def test_received_order_stays_pending_until_prepared(consumer, order):
    deliver(consumer, 7, express_message(order, prediction_for(order)))

    assert [o["order_id"] for o in consumer.pending()] == [order.order_id]
    assert consumer._channel.acked == []

    assert consumer.mark_prepared(7) is True
    assert consumer.pending() == []
    assert consumer._channel.acked == [7]


def test_unknown_or_already_prepared_order_is_refused(consumer):
    assert consumer.mark_prepared(42) is False


def test_unreadable_message_is_rejected_without_requeue(consumer):
    deliver(consumer, 3, b"pas du json")

    assert consumer.pending() == []
    assert consumer._channel.nacked == [(3, False)]


def test_logistician_interface_lists_and_prepares_orders(consumer, order):
    deliver(consumer, 5, express_message(order, prediction_for(order)))
    client = TestClient(create_logistician_app(consumer))

    assert client.get("/").status_code == 200
    [delivery] = client.get("/livraisons").json()
    assert delivery["order_id"] == order.order_id

    assert client.post(f"/livraisons/{delivery['id']}/preparee").status_code == 204
    assert client.get("/livraisons").json() == []
    assert client.post(f"/livraisons/{delivery['id']}/preparee").status_code == 404


@pytest.mark.skipif(
    not TEST_RABBITMQ_URL, reason="TEST_RABBITMQ_URL absent : pas de RabbitMQ de test"
)
def test_published_order_reaches_the_logistician_and_leaves_the_queue_once_prepared(order):
    """Vrai RabbitMQ : publication par l'API, réception, puis acquittement à la préparation."""
    with pika.BlockingConnection(pika.URLParameters(TEST_RABBITMQ_URL)) as connection:
        connection.channel().queue_delete(queue=QUEUE_NAME)
    order = replace(order, order_id="CMD-STREAMING")
    consumer = ExpressOrderConsumer(TEST_RABBITMQ_URL)
    consumer.start()

    RabbitMqExpressPublisher(TEST_RABBITMQ_URL).publish(order, prediction_for(order))

    deadline = time.monotonic() + 10
    while not consumer.pending() and time.monotonic() < deadline:
        time.sleep(0.1)
    [delivery] = consumer.pending()
    assert delivery["order_id"] == "CMD-STREAMING"

    assert consumer.mark_prepared(delivery["id"])
    time.sleep(1)  # laisse le thread de la connexion envoyer l'acquittement
    # Connexion coupée : une commande non acquittée reviendrait dans la file, pas celle-ci.
    consumer._connection.add_callback_threadsafe(consumer._connection.close)
    time.sleep(1)
    with pika.BlockingConnection(pika.URLParameters(TEST_RABBITMQ_URL)) as connection:
        queue = connection.channel().queue_declare(queue=QUEUE_NAME, passive=True)
    assert queue.method.message_count == 0
