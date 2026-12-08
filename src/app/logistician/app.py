"""Interface web du logisticien : les livraisons express de la journée à préparer (ADR-0015)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse

from .express_order_consumer import ExpressOrderConsumer

PAGE = Path(__file__).parent / "static" / "index.html"


def create_logistician_app(consumer: ExpressOrderConsumer) -> FastAPI:
    """Page, liste des commandes à préparer, et marquage d'une commande préparée."""
    app = FastAPI(title="Livraisons express à préparer")

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(PAGE, media_type="text/html")

    @app.get("/livraisons")
    def deliveries() -> list[dict[str, Any]]:
        return consumer.pending()

    @app.post("/livraisons/{delivery_id}/preparee", status_code=204)
    def prepared(delivery_id: int) -> Response:
        if not consumer.mark_prepared(delivery_id):
            raise HTTPException(status_code=404, detail="Commande inconnue ou déjà préparée")
        return Response(status_code=204)

    return app
