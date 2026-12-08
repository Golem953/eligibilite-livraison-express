"""API HTTP de livraison express : prédiction, santé et métriques.

Chaque commande éligible à l'express est aussi publiée dans RabbitMQ pour le logisticien
(ADR-0015).
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import replace
from secrets import compare_digest

from fastapi import Depends, FastAPI, HTTPException, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import APIKeyHeader
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import Settings
from ..core.core import build_express_publisher, build_prediction_service
from ..core.learning.canary_predict import CanaryPredict
from ..core.learning.ml_predict import MLPredict
from ..domain.entities.prediction_entity import PredictionEntity
from ..domain.interface.express_publisher_interface import ExpressPublisherInterface
from ..infrastructure.implementation.tracing import tracer
from .api_metrics import ApiMetrics
from .order_request import OrderRequest

logger = logging.getLogger(__name__)

# Déclarée ainsi, la clé apparaît comme schéma de sécurité dans /docs (ADR-0007).
API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)
ERROR_CODES = {
    401: "unauthorized",
    404: "not_found",
    405: "method_not_allowed",
    503: "model_unavailable",
}


def _error(status_code: int, code: str, message: str, **extra) -> JSONResponse:
    """Format unique des erreurs de l'API : `code`, `message`, jamais de détail interne."""
    return JSONResponse(
        status_code=status_code, content={"code": code, "message": message, **extra}
    )


def create_app(
    settings: Settings | None = None,
    predict_service: MLPredict | CanaryPredict | None = None,
    express_publisher: ExpressPublisherInterface | None = None,
) -> FastAPI:
    """Créer l'API.

    Sans `predict_service`, le modèle enregistré est chargé une seule fois, ici. Sans
    `express_publisher`, il vient de `RABBITMQ_URL` (aucune publication si elle est vide).
    Les tests peuvent fournir les deux directement.
    """
    api = FastAPI(title="Livraison Express Lite")
    settings = settings or Settings()

    if predict_service is None:
        try:
            predict_service = build_prediction_service(settings)
        except Exception:
            logger.exception("Impossible de charger le modèle au démarrage de l'API")
    if predict_service is None:
        logger.warning("API démarrée sans modèle chargé")
    api.state.predict_service = predict_service
    if express_publisher is None:
        express_publisher = build_express_publisher(settings)
    metrics = ApiMetrics(
        gauges={
            "livraison_model_loaded": (
                "1 si un modèle est chargé, 0 sinon.",
                lambda: int(api.state.predict_service is not None),
            ),
        }
    )

    api_keys = [key.strip().encode() for key in settings.api_keys.split(",") if key.strip()]
    if not api_keys:
        logger.warning("API_KEYS vide : toutes les requêtes sur /predict seront refusées (401)")

    def require_api_key(key: str | None = Security(API_KEY_HEADER)) -> None:
        # Comparaison en temps constant : une clé ne se devine pas caractère par caractère.
        if key is None or not any(compare_digest(key.encode(), allowed) for allowed in api_keys):
            raise HTTPException(status_code=401, detail="Clé d'API absente ou invalide")

    @api.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error(
            exc.status_code, ERROR_CODES.get(exc.status_code, "http_error"), str(exc.detail)
        )

    @api.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Le champ et la règle enfreinte, sans recopier la valeur reçue.
        details = [
            {"field": ".".join(str(part) for part in error["loc"][1:]), "message": error["msg"]}
            for error in exc.errors()
        ]
        return _error(422, "invalid_request", "Commande invalide", details=details)

    @api.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        # La trace ne va que dans les logs du serveur, jamais dans la réponse.
        logger.error("Erreur inattendue sur %s", request.url.path, exc_info=exc)
        return _error(500, "internal_error", "Erreur interne")

    @api.middleware("http")
    async def measure(request: Request, call_next):
        """Métriques de chaque requête (ADR-0008).

        La trace de la requête (ADR-0009) est créée par FastAPI lui-même, qui reprend un
        éventuel `traceparent` reçu : il suffit qu'OpenTelemetry soit configuré.
        """
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            # Le modèle de route (/predict), pas le chemin brut : un nombre fini de séries.
            route = getattr(request.scope.get("route"), "path", "autre")
            metrics.record_request(route, request.method, status, time.perf_counter() - start)

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/health/ready")
    def health_ready(request: Request):
        if request.app.state.predict_service is None:
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "reason": "model_unavailable"},
            )
        return {"status": "ready"}

    @api.post(
        "/predict",
        response_model=PredictionEntity,
        dependencies=[Depends(require_api_key)],
    )
    def predict(payload: OrderRequest, request: Request) -> PredictionEntity:
        predict_service = request.app.state.predict_service
        if predict_service is None:
            raise HTTPException(status_code=503, detail="Modèle indisponible")

        order = payload.to_entity()
        # Sans identifiant, le logisticien notifié ne saurait pas de quelle commande il s'agit.
        if order.order_id is None:
            order = replace(order, order_id=str(uuid.uuid4()))
        with tracer.start_as_current_span("prédiction") as span:
            prediction = predict_service.predict(order)
            span.set_attribute("order_id", prediction.order_id)
            span.set_attribute("model_version", prediction.model_version)
            span.set_attribute("decision", prediction.decision)
            # Une ligne par prédiction, avec le trace_id : on la retrouve depuis Jaeger (ADR-0010).
            logger.info(
                "Prédiction servie (order_id=%s, model_version=%s, decision=%s)",
                prediction.order_id,
                prediction.model_version,
                prediction.decision,
            )
        metrics.record_prediction(
            prediction.model_version, prediction.decision, prediction.probability
        )
        if prediction.express_eligible and express_publisher is not None:
            try:
                express_publisher.publish(order, prediction)
                metrics.record_publication(ok=True)
            except Exception:
                # Le client a sa prédiction ; seule la notification au logisticien est perdue.
                logger.exception("Commande express %s non publiée", order.order_id)
                metrics.record_publication(ok=False)
        return prediction

    @api.get("/metrics", response_class=PlainTextResponse)
    def export_metrics() -> str:
        """Métriques au format Prometheus. Publique comme /health : des compteurs, aucune donnée.

        Le reverse proxy ne doit pas l'exposer sur Internet (ADR-0008).
        """
        return metrics.render()

    return api
