"""Consommateur de la file `commandes_express` : les livraisons express à préparer (ADR-0015).

Un message n'est acquitté auprès de RabbitMQ que lorsque le logisticien marque la
commande « préparée ». Tant qu'il ne l'est pas, il reste dans la file : si l'interface
redémarre ou perd la connexion, RabbitMQ redistribue toutes les commandes en attente.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from functools import partial
from typing import Any

import pika
from opentelemetry.trace import SpanKind
from pika.adapters.blocking_connection import BlockingChannel

from ..infrastructure.implementation.rabbitmq_express_publisher import QUEUE_NAME, declare_queue
from ..infrastructure.implementation.telemetry import extract_context, tracer

logger = logging.getLogger(__name__)

RECONNECT_SECONDS = 5
# Nombre de commandes en attente de préparation qu'un logisticien peut avoir à l'écran.
PREFETCH = 1000


class ExpressOrderConsumer:
    """Livraisons express à préparer, lues dans RabbitMQ par un thread dédié."""

    def __init__(self, url: str):
        self._parameters = pika.URLParameters(url)
        self._lock = threading.Lock()
        # Commande à préparer, et en-têtes de trace du message pour la suite de la trace.
        self._pending: dict[int, tuple[dict[str, Any], dict]] = {}
        self._connection: pika.BlockingConnection | None = None
        self._channel: BlockingChannel | None = None

    def start(self) -> None:
        """Lance la lecture de la file dans un thread de fond, qui se reconnecte seul."""
        threading.Thread(target=self._run, name="consommateur-express", daemon=True).start()

    def pending(self) -> list[dict[str, Any]]:
        """Commandes à préparer, de la plus ancienne à la plus récente."""
        with self._lock:
            orders = [{"id": tag, **order} for tag, (order, _) in self._pending.items()]
        return sorted(orders, key=lambda order: order.get("prediction_timestamp", ""))

    def mark_prepared(self, delivery_id: int) -> bool:
        """Retire la commande et l'acquitte : RabbitMQ la supprime de la file."""
        with self._lock:
            entry = self._pending.pop(delivery_id, None)
            if entry is None:
                return False
            connection, channel = self._connection, self._channel
        order, headers = entry
        with tracer.start_as_current_span(
            "commande préparée", context=extract_context(headers)
        ) as span:
            span.set_attribute("order_id", str(order.get("order_id")))
            # Pika n'est pas thread-safe : l'acquittement est confié au thread de la connexion.
            try:
                connection.add_callback_threadsafe(partial(channel.basic_ack, delivery_id))
            except pika.exceptions.AMQPError:
                # Connexion perdue entre-temps : la commande sera redistribuée à la reconnexion.
                logger.warning("Acquittement impossible, la commande %s reviendra", delivery_id)
        return True

    def on_message(self, channel: BlockingChannel, method, properties, body: bytes) -> None:
        try:
            order = json.loads(body)
            if not isinstance(order, dict):
                raise ValueError("le message n'est pas un objet JSON")
        except ValueError:
            # Message illisible : rejeté sans être remis en file, pour ne pas boucler dessus.
            logger.error("Message ignoré dans %s : contenu invalide", QUEUE_NAME)
            channel.basic_nack(method.delivery_tag, requeue=False)
            return
        headers = getattr(properties, "headers", None) or {}
        with tracer.start_as_current_span(
            f"réception {QUEUE_NAME}", context=extract_context(headers), kind=SpanKind.CONSUMER
        ) as span:
            span.set_attribute("order_id", str(order.get("order_id")))
            with self._lock:
                self._pending[method.delivery_tag] = (order, headers)
            logger.info("Commande express à préparer : %s", order.get("order_id"))

    def _run(self) -> None:
        while True:
            try:
                self._consume()
            except pika.exceptions.AMQPError:
                logger.exception("Connexion à RabbitMQ perdue")
            with self._lock:
                # Non acquittées, ces commandes seront redistribuées après la reconnexion.
                self._pending.clear()
            time.sleep(RECONNECT_SECONDS)

    def _consume(self) -> None:
        connection = pika.BlockingConnection(self._parameters)
        channel = connection.channel()
        declare_queue(channel)
        channel.basic_qos(prefetch_count=PREFETCH)
        channel.basic_consume(queue=QUEUE_NAME, on_message_callback=self.on_message)
        with self._lock:
            self._connection, self._channel = connection, channel
        logger.info("En attente des commandes express de %s", QUEUE_NAME)
        channel.start_consuming()
