"""Métriques de l'API au format texte de Prometheus, servies par `GET /metrics` (ADR-0011).

Écrites à la main plutôt qu'avec `prometheus_client` : quelques compteurs suffisent,
sans dépendance de plus. Les valeurs vivent dans le processus de l'API et repartent
de zéro à chaque redémarrage, ce que Prometheus gère (`rate()` détecte la remise à zéro).
"""

from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Callable

Labels = tuple[tuple[str, str], ...]


class ApiMetrics:
    """Compteurs des requêtes et des prédictions, et indicateurs d'état, thread-safe."""

    def __init__(self, gauges: dict[str, tuple[str, Callable[[], float]]] | None = None):
        self._lock = threading.Lock()
        self._requests: defaultdict[Labels, int] = defaultdict(int)
        self._duration_sum: defaultdict[Labels, float] = defaultdict(float)
        self._duration_count: defaultdict[Labels, int] = defaultdict(int)
        self._predictions: defaultdict[Labels, int] = defaultdict(int)
        self._publications: defaultdict[Labels, int] = defaultdict(int)
        # nom -> (aide, fonction qui lit la valeur au moment de l'export)
        self._gauges = gauges or {}

    def record_request(self, route: str, method: str, status: int, seconds: float) -> None:
        with self._lock:
            self._requests[(("route", route), ("method", method), ("status", str(status)))] += 1
            self._duration_sum[(("route", route),)] += seconds
            self._duration_count[(("route", route),)] += 1

    def record_prediction(self, model_version: str, decision: str) -> None:
        with self._lock:
            self._predictions[(("model_version", model_version), ("decision", decision))] += 1

    def record_publication(self, ok: bool) -> None:
        with self._lock:
            self._publications[(("result", "ok" if ok else "error"),)] += 1

    def render(self) -> str:
        with self._lock:
            families = [
                (
                    "livraison_http_requests_total",
                    "counter",
                    "Requêtes HTTP traitées.",
                    dict(self._requests),
                ),
                (
                    "livraison_http_request_duration_seconds_sum",
                    "counter",
                    "Durée cumulée des requêtes, en secondes.",
                    dict(self._duration_sum),
                ),
                (
                    "livraison_http_request_duration_seconds_count",
                    "counter",
                    "Nombre de requêtes chronométrées.",
                    dict(self._duration_count),
                ),
                (
                    "livraison_predictions_total",
                    "counter",
                    "Prédictions servies, par version du modèle et par décision.",
                    dict(self._predictions),
                ),
                (
                    "livraison_express_publications_total",
                    "counter",
                    "Commandes express publiées dans RabbitMQ, par résultat.",
                    dict(self._publications),
                ),
            ]
        lines = []
        for name, kind, help_text, samples in families:
            lines += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}"]
            lines += [
                f"{name}{_labels(labels)} {value}" for labels, value in sorted(samples.items())
            ]
        for name, (help_text, read) in self._gauges.items():
            lines += [f"# HELP {name} {help_text}", f"# TYPE {name} gauge", f"{name} {read()}"]
        return "\n".join(lines) + "\n"


def _labels(labels: Labels) -> str:
    if not labels:
        return ""
    escaped = (value.replace("\\", "\\\\").replace('"', '\\"') for _, value in labels)
    return "{" + ",".join(f'{key}="{value}"' for (key, _), value in zip(labels, escaped)) + "}"
