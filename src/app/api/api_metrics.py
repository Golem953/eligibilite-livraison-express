"""Métriques de l'API au format texte de Prometheus, servies par `GET /metrics` (ADR-0008).

Écrites à la main plutôt qu'avec `prometheus_client` : quelques compteurs et deux
histogrammes suffisent, sans dépendance de plus. Les valeurs vivent dans le processus
de l'API et repartent de zéro à chaque redémarrage, ce que Prometheus gère (`rate()`
détecte la remise à zéro).
"""

from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Callable

Labels = tuple[tuple[str, str], ...]

# Bornes des histogrammes. La latence sert au SLO de l'ADR-0008 (95 % des prédictions
# en moins de 200 ms) ; la probabilité montre une dérive des prédictions (ADR-0011).
LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.2, 0.5, 1.0, 2.5)
PROBABILITY_BUCKETS = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)


class _Histogram:
    """Histogramme cumulatif Prometheus : compteurs par borne, somme et nombre."""

    def __init__(self, buckets: tuple[float, ...]):
        self.buckets = buckets
        self.counts: defaultdict[Labels, list[int]] = defaultdict(lambda: [0] * len(buckets))
        self.sums: defaultdict[Labels, float] = defaultdict(float)
        self.totals: defaultdict[Labels, int] = defaultdict(int)

    def observe(self, labels: Labels, value: float) -> None:
        counts = self.counts[labels]
        for index, bound in enumerate(self.buckets):
            if value <= bound:
                counts[index] += 1
        self.sums[labels] += value
        self.totals[labels] += 1

    def samples(self, name: str) -> list[str]:
        lines = []
        for labels in sorted(self.totals):
            for bound, count in zip(self.buckets, self.counts[labels]):
                lines.append(f"{name}_bucket{_labels(labels + (('le', str(bound)),))} {count}")
            lines.append(
                f"{name}_bucket{_labels(labels + (('le', '+Inf'),))} {self.totals[labels]}"
            )
            lines.append(f"{name}_sum{_labels(labels)} {self.sums[labels]}")
            lines.append(f"{name}_count{_labels(labels)} {self.totals[labels]}")
        return lines


class ApiMetrics:
    """Compteurs, histogrammes et indicateurs d'état de l'API, thread-safe."""

    def __init__(self, gauges: dict[str, tuple[str, Callable[[], float]]] | None = None):
        self._lock = threading.Lock()
        self._requests: defaultdict[Labels, int] = defaultdict(int)
        self._durations = _Histogram(LATENCY_BUCKETS)
        self._predictions: defaultdict[Labels, int] = defaultdict(int)
        self._probabilities = _Histogram(PROBABILITY_BUCKETS)
        self._publications: defaultdict[Labels, int] = defaultdict(int)
        # nom -> (aide, fonction qui lit la valeur au moment de l'export)
        self._gauges = gauges or {}

    def record_request(self, route: str, method: str, status: int, seconds: float) -> None:
        with self._lock:
            self._requests[(("route", route), ("method", method), ("status", str(status)))] += 1
            self._durations.observe((("route", route),), seconds)

    def record_prediction(self, model_version: str, decision: str, probability: float) -> None:
        with self._lock:
            self._predictions[(("model_version", model_version), ("decision", decision))] += 1
            self._probabilities.observe((("model_version", model_version),), probability)

    def record_publication(self, ok: bool) -> None:
        with self._lock:
            self._publications[(("result", "ok" if ok else "error"),)] += 1

    def render(self) -> str:
        lines: list[str] = []

        def family(name: str, kind: str, help_text: str, samples: list[str]) -> None:
            lines.extend([f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", *samples])

        def counter(name: str, values: dict[Labels, int]) -> list[str]:
            return [f"{name}{_labels(labels)} {value}" for labels, value in sorted(values.items())]

        with self._lock:
            family(
                "livraison_http_requests_total",
                "counter",
                "Requêtes HTTP traitées, par route, méthode et statut.",
                counter("livraison_http_requests_total", self._requests),
            )
            family(
                "livraison_http_request_duration_seconds",
                "histogram",
                "Durée des requêtes HTTP, en secondes.",
                self._durations.samples("livraison_http_request_duration_seconds"),
            )
            family(
                "livraison_predictions_total",
                "counter",
                "Prédictions servies, par version du modèle et par décision.",
                counter("livraison_predictions_total", self._predictions),
            )
            family(
                "livraison_prediction_probability",
                "histogram",
                "Probabilité d'éligibilité prédite, par version du modèle.",
                self._probabilities.samples("livraison_prediction_probability"),
            )
            family(
                "livraison_express_publications_total",
                "counter",
                "Commandes express publiées dans RabbitMQ, par résultat.",
                counter("livraison_express_publications_total", self._publications),
            )
        for name, (help_text, read) in self._gauges.items():
            family(name, "gauge", help_text, [f"{name} {read()}"])
        return "\n".join(lines) + "\n"


def _labels(labels: Labels) -> str:
    if not labels:
        return ""
    escaped = (value.replace("\\", "\\\\").replace('"', '\\"') for _, value in labels)
    return "{" + ",".join(f'{key}="{value}"' for (key, _), value in zip(labels, escaped)) + "}"
