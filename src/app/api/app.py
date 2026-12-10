"""API HTTP de livraison express : prédiction et santé.

Chaque commande éligible à l'express est aussi publiée dans RabbitMQ pour le logisticien
(ADR-0017).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from secrets import compare_digest

from fastapi import Depends, FastAPI, HTTPException, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import Settings
from ..core.core import build_express_publisher, build_prediction_service
from ..core.learning.canary_predict import CanaryPredict
from ..core.learning.ml_predict import MLPredict
from ..domain.entities.prediction_entity import PredictionEntity
from ..domain.interface.express_publisher_interface import ExpressPublisherInterface
from ..infrastructure.implementation.telemetry import meter, tracer
from .order_request import OrderRequest

logger = logging.getLogger(__name__)

# Déclarée ainsi, la clé apparaît comme schéma de sécurité dans /docs (ADR-0007).
API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)
# Métriques métier envoyées à Traceway (ADR-0008, ADR-0011). Le trafic, les erreurs et la
# latence de chaque route, Traceway les calcule lui-même à partir des traces (ADR-0009).
PREDICTIONS = meter.create_counter(
    "livraison.predictions", description="Prédictions servies, par version du modèle et décision."
)
PROBABILITY = meter.create_histogram(
    "livraison.prediction.probability",
    description="Probabilité d'éligibilité prédite, par version du modèle.",
    explicit_bucket_boundaries_advisory=[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
)
PUBLICATIONS = meter.create_counter(
    "livraison.express.publications",
    description="Commandes express publiées dans RabbitMQ, par résultat (ok, error).",
)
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
            # Une ligne par prédiction, envoyée à Traceway avec le trace_id de la trace (ADR-0010).
            logger.info(
                "Prédiction servie (order_id=%s, model_version=%s, decision=%s)",
                prediction.order_id,
                prediction.model_version,
                prediction.decision,
            )
        attributes = {"model_version": prediction.model_version}
        PREDICTIONS.add(1, attributes | {"decision": prediction.decision})
        PROBABILITY.record(prediction.probability, attributes)
        if prediction.express_eligible and express_publisher is not None:
            try:
                express_publisher.publish(order, prediction)
                PUBLICATIONS.add(1, {"result": "ok"})
            except Exception:
                # Le client a sa prédiction ; seule la notification au logisticien est perdue.
                logger.exception("Commande express %s non publiée", order.order_id)
                PUBLICATIONS.add(1, {"result": "error"})
        return prediction

    return api
