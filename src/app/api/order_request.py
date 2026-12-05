"""Corps de `POST /predict` : la validation stricte d'une commande (ADR-0007).

Distinct de `OrderEntity`, qui reste une dataclass du domaine sans dépendance à l'API.
Les catégories acceptées sont celles des deux sources de données du modèle : le
générateur de dev (`normal`, `banlieue`, `premium`...) et l'ERP (`clear`, `suburb`,
`business`...).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..domain.entities.order_entity import OrderEntity

Weather = Literal["normal", "pluie", "neige", "orage", "clear", "rain", "wind", "snow"]
DeliveryZone = Literal["centre", "proche_banlieue", "banlieue", "rurale", "suburb", "rural"]
CustomerType = Literal["standard", "premium", "individual", "business"]


class OrderRequest(BaseModel):
    """Une commande à évaluer. Champ inconnu, manquant ou hors bornes : erreur 422."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    hour: int = Field(ge=0, le=23)
    day_of_week: int = Field(ge=0, le=6)
    weekend: Literal[0, 1]
    distance_km: float = Field(ge=0)
    order_value_eur: float = Field(ge=0)
    weight_kg: float = Field(ge=0)
    stock_available: Literal[0, 1]
    preparation_time_min: float = Field(ge=0)
    # Pas de borne haute : de 0 à 1 dans le générateur de dev, de 5 à 50 dans l'ERP.
    carrier_capacity: float = Field(ge=0)
    weather: Weather
    delivery_zone: DeliveryZone
    customer_type: CustomerType
    order_id: str | None = Field(default=None, min_length=1, max_length=64)

    def to_entity(self) -> OrderEntity:
        return OrderEntity(**self.model_dump())
