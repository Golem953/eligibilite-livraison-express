"""`ExpressPublisherInterface` avec RabbitMQ et Pika, le module du cours #6 (ADR-0017).

L'API publie chaque commande express dans la file `commandes_express`. Le logisticien
la consomme (`logistician/express_order_consumer.py`) : une commande reste dans la file
jusqu'à ce qu'il l'ait préparée, même si son interface est fermée.
"""

from __future__ import annotations

import json
import logging
import threading

import pika
from opentelemetry.trace import SpanKind
from pika.adapters.blocking_connection import BlockingChannel

from ...domain.entities.order_entity import OrderEntity
from ...domain.entities.prediction_entity import PredictionEntity
from ...domain.interface.express_publisher_interface import ExpressPublisherInterface
from .telemetry import inject_context, tracer

logger = logging.getLogger(__name__)

QUEUE_NAME = "commandes_express"


def declare_queue(channel: BlockingChannel) -> None:
    """Déclare la file, côté publieur comme côté consommateur : le premier arrivé la crée.

    Durable et de type quorum, comme dans le cours : les commandes survivent à un
    redémarrage de RabbitMQ.
    """
    channel.queue_declare(queue=QUEUE_NAME, durable=True, arguments={"x-queue-type": "quorum"})


def express_message(order: OrderEntity, prediction: PredictionEntity) -> bytes:
    """Contenu du message : ce dont le logisticien a besoin pour préparer la livraison."""
    return json.dumps(
        {
            "order_id": prediction.order_id,
            "delivery_zone": order.delivery_zone,
            "distance_km": order.distance_km,
            "weight_kg": order.weight_kg,
            "probability": prediction.probability,
            "model_version": prediction.model_version,
            "prediction_timestamp": prediction.prediction_timestamp,
        },
        ensure_ascii=False,
    ).encode()


class RabbitMqExpressPublisher(ExpressPublisherInterface):
    """Publie dans `commandes_express`, avec accusé de réception de RabbitMQ.

    Une seule connexion, protégée par un verrou : la connexion bloquante de Pika ne se
    partage pas entre threads, et FastAPI traite `/predict` dans plusieurs threads.
    """

    def __init__(self, url: str):
        self._parameters = pika.URLParameters(url)
        self._lock = threading.Lock()
        self._connection: pika.BlockingConnection | None = None
        self._channel: BlockingChannel | None = None

    def publish(self, order: OrderEntity, prediction: PredictionEntity) -> None:
        body = express_message(order, prediction)
        with (
            tracer.start_as_current_span(f"publication {QUEUE_NAME}", kind=SpanKind.PRODUCER),
            self._lock,
        ):
            # Le contexte de trace part avec le message : le logisticien continue la trace.
            properties = pika.BasicProperties(
                content_type="application/json",
                delivery_mode=pika.DeliveryMode.Persistent,
                headers=inject_context(),
            )
            # Une connexion restée inactive a pu être fermée par RabbitMQ : on réessaie une fois.
            for attempt in (1, 2):
                try:
                    self._open_channel().basic_publish(
                        exchange="",
                        routing_key=QUEUE_NAME,
                        body=body,
                        properties=properties,
                        mandatory=True,
                    )
                    return
                except pika.exceptions.AMQPError:
                    self._close()
                    if attempt == 2:
                        raise

    def _open_channel(self) -> BlockingChannel:
        if self._channel is None or self._channel.is_closed:
            self._connection = pika.BlockingConnection(self._parameters)
            self._channel = self._connection.channel()
            # Accusés de réception : basic_publish lève une exception si RabbitMQ refuse.
            self._channel.confirm_delivery()
            declare_queue(self._channel)
        return self._channel

    def _close(self) -> None:
        try:
            if self._connection is not None and self._connection.is_open:
                self._connection.close()
        except pika.exceptions.AMQPError:
            logger.debug("Connexion RabbitMQ déjà fermée")
        self._connection = self._channel = None
