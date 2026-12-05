"""Diffusion en temps réel des commandes éligibles à l'express (ADR-0012).

Chaque abonné (un logisticien connecté à `GET /stream/express`) a sa propre file
d'attente. `/predict` publie depuis le thread qui traite la requête ; la file est
remplie dans la boucle asyncio de l'abonné, qui seule peut la manipuler sans risque.

shortcut: les abonnés sont en mémoire, dans le processus de l'API. Avec plusieurs
workers ou plusieurs conteneurs, un abonné ne verrait que les commandes de son
processus : il faudra alors un bus de messages (Redis Pub/Sub, NATS...).
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

Event = dict[str, Any]


class ExpressNotifier:
    """Abonnements aux commandes express, et publication vers tous les abonnés."""

    def __init__(self, queue_size: int = 100):
        self._queue_size = queue_size
        self._subscribers: dict[asyncio.Queue[Event], asyncio.AbstractEventLoop] = {}
        self._lock = threading.Lock()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def subscribe(self) -> asyncio.Queue[Event]:
        """Ouvre un abonnement. À appeler depuis la boucle asyncio de l'abonné."""
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=self._queue_size)
        with self._lock:
            self._subscribers[queue] = asyncio.get_running_loop()
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event]) -> None:
        with self._lock:
            self._subscribers.pop(queue, None)

    def publish(self, event: Event) -> None:
        """Envoie l'événement à chaque abonné. Utilisable depuis n'importe quel thread."""
        with self._lock:
            subscribers = list(self._subscribers.items())
        for queue, loop in subscribers:
            try:
                loop.call_soon_threadsafe(self._put, queue, event)
            except RuntimeError:  # boucle fermée : l'abonné est parti
                self.unsubscribe(queue)

    @staticmethod
    def _put(queue: asyncio.Queue[Event], event: Event) -> None:
        # Abonné trop lent : on perd sa plus vieille notification plutôt que de bloquer l'API.
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(event)
