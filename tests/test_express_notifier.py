"""Diffusion temps réel des commandes express : abonnements et publication (ADR-0012)."""

import asyncio
import threading

from app.api.express_notifier import ExpressNotifier


def test_event_published_from_another_thread_reaches_every_subscriber():
    """/predict publie depuis un thread du pool ; chaque abonné reçoit dans sa boucle."""
    notifier = ExpressNotifier()

    async def scenario():
        first, second = notifier.subscribe(), notifier.subscribe()
        thread = threading.Thread(target=notifier.publish, args=({"order_id": "CMD-1"},))
        thread.start()
        thread.join()
        received = [await asyncio.wait_for(queue.get(), 1) for queue in (first, second)]
        notifier.unsubscribe(first)
        return received

    assert asyncio.run(scenario()) == [{"order_id": "CMD-1"}, {"order_id": "CMD-1"}]
    assert notifier.subscriber_count == 1


def test_slow_subscriber_loses_oldest_event_instead_of_blocking():
    notifier = ExpressNotifier(queue_size=2)

    async def scenario():
        queue = notifier.subscribe()
        for number in range(3):
            notifier.publish({"order_id": f"CMD-{number}"})
        await asyncio.sleep(0)  # laisse la boucle remplir la file
        return [queue.get_nowait()["order_id"] for _ in range(queue.qsize())]

    assert asyncio.run(scenario()) == ["CMD-1", "CMD-2"]


def test_subscriber_whose_loop_is_closed_is_dropped():
    notifier = ExpressNotifier()

    async def subscribe():
        notifier.subscribe()

    asyncio.run(subscribe())  # la boucle se ferme avec l'abonnement encore ouvert
    notifier.publish({"order_id": "CMD-1"})

    assert notifier.subscriber_count == 0
