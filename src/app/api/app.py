"""API HTTP minimale de livraison express."""

from __future__ import annotations

import logging
from secrets import compare_digest

from fastapi import Depends, FastAPI, HTTPException, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import Settings
from ..core.core import build_prediction_service
from ..core.learning.canary_predict import CanaryPredict
from ..core.learning.ml_predict import MLPredict
from ..domain.entities.prediction_entity import PredictionEntity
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
) -> FastAPI:
    """Créer l'API.

    Sans `predict_service`, le modèle enregistré est chargé une seule fois, ici. Les
    tests peuvent en fournir un directement, sans fichier.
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

        return predict_service.predict(payload.to_entity())

    return api
