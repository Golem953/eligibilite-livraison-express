"""API HTTP de livraison express : prédiction, santé, métriques et notifications en temps réel."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import replace
from pathlib import Path
from secrets import compare_digest

from fastapi import Depends, FastAPI, HTTPException, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.security import APIKeyHeader
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config import Settings
from ..core.core import build_prediction_service
from ..core.learning.canary_predict import CanaryPredict
from ..core.learning.ml_predict import MLPredict
from ..domain.entities.prediction_entity import PredictionEntity
from .api_metrics import ApiMetrics
from .express_notifier import ExpressNotifier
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
LOGISTICIAN_PAGE = Path(__file__).parent / "static" / "logisticien.html"
# Un commentaire SSE régulier garde la connexion ouverte à travers proxys et pare-feux.
KEEP_ALIVE_SECONDS = 15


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
    notifier = ExpressNotifier()
    api.state.express_notifier = notifier
    metrics = ApiMetrics(
        gauges={
            "livraison_model_loaded": (
                "1 si un modèle est chargé, 0 sinon.",
                lambda: int(api.state.predict_service is not None),
            ),
            "livraison_express_subscribers": (
                "Logisticiens connectés au flux temps réel.",
                lambda: notifier.subscriber_count,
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
        prediction = predict_service.predict(order)
        metrics.record_prediction(prediction.model_version, prediction.decision)
        if prediction.express_eligible:
            notifier.publish(
                {
                    "order_id": prediction.order_id,
                    "delivery_zone": order.delivery_zone,
                    "probability": prediction.probability,
                    "model_version": prediction.model_version,
                    "prediction_timestamp": prediction.prediction_timestamp,
                }
            )
        return prediction

    @api.get("/metrics", response_class=PlainTextResponse)
    def export_metrics() -> str:
        """Métriques au format Prometheus. Publique comme /health : des compteurs, aucune donnée.

        Le reverse proxy ne doit pas l'exposer sur Internet (ADR-0011).
        """
        return metrics.render()

    @api.get("/stream/express", dependencies=[Depends(require_api_key)])
    async def stream_express(request: Request) -> StreamingResponse:
        """Flux Server-Sent Events : un événement `express` par commande éligible (ADR-0012)."""
        queue = notifier.subscribe()

        async def events():
            try:
                yield ": connecté\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(queue.get(), KEEP_ALIVE_SECONDS)
                    except TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    yield f"event: express\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
            finally:
                notifier.unsubscribe(queue)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @api.get("/logisticien", include_in_schema=False)
    def logistician_page() -> FileResponse:
        """Page web du logisticien : elle se connecte au flux avec sa clé d'API."""
        return FileResponse(LOGISTICIAN_PAGE, media_type="text/html")

    return api
