"""Interface : publication des commandes éligibles à l'express, pour le logisticien (ADR-0015).

L'API ne connaît que cette interface. L'implémentation, RabbitMQ, est dans
`infrastructure/implementation/`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..entities.order_entity import OrderEntity
from ..entities.prediction_entity import PredictionEntity


class ExpressPublisherInterface(ABC):
    """Envoie au logisticien une commande que le modèle juge éligible à l'express."""

    @abstractmethod
    def publish(self, order: OrderEntity, prediction: PredictionEntity) -> None:
        """Publie la commande. Lève une exception si le message n'a pas été accepté."""
