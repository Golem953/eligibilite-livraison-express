"""API HTTP : statuts, contrat de réponse et validation des entrées."""

import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.app import create_app
from app.core.learning.ml_predict import MLPredict
from app.domain.interface.express_publisher_interface import ExpressPublisherInterface

API_KEY = "cle-de-test"


@pytest.fixture
def settings_with_key(settings):
    """Configuration de test avec deux clés d'API acceptées."""
    return settings.model_copy(update={"api_keys": f"autre-cle, {API_KEY}"})


@pytest.fixture
def client(settings_with_key):
    """API démarrée sans modèle : MODEL_PATH pointe vers un fichier qui n'existe pas."""
    return TestClient(create_app(settings_with_key), headers={"X-API-Key": API_KEY})


@pytest.fixture
def client_with_model(fake_model, settings_with_key):
    """API avec un modèle factice (probabilité 0,8), fourni sans fichier."""
    service = MLPredict(fake_model(0.8), threshold=0.5, model_version="test")
    app = create_app(settings_with_key, predict_service=service)
    return TestClient(app, headers={"X-API-Key": API_KEY})


def test_api_does_not_import_training_code():
    """ADR-0012 : l'API n'importe ni MLflow ni le code d'entraînement.

    Lancé dans un processus séparé, car d'autres tests ont déjà importé MLflow.
    """
    code = (
        "import sys, app.api.app; "
        "loaded = [m for m in ('mlflow', 'app.core.learning.ml_trainer') if m in sys.modules]; "
        "print(','.join(loaded))"
    )
    src = Path(__file__).resolve().parents[1] / "src"
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONPATH": str(src)},
    )

    assert result.stdout.strip() == ""


def test_health_is_always_ok(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_is_503_without_model(client):
    response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["reason"] == "model_unavailable"


def test_predict_is_503_without_model(client, order):
    response = client.post("/predict", json=asdict(order))

    assert response.status_code == 503


def test_ready_is_200_with_model(client_with_model):
    assert client_with_model.get("/health/ready").status_code == 200


def test_predict_returns_the_prediction_contract(client_with_model, order):
    response = client_with_model.post("/predict", json=asdict(order))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "express_eligible",
        "decision",
        "probability",
        "model_version",
        "prediction_timestamp",
        "order_id",
    }
    assert body["order_id"] == "CMD-TEST"
    assert body["express_eligible"] is True
    assert body["decision"] == "oui"
    assert body["probability"] == 0.8


def test_predict_rejects_an_invalid_order(client_with_model, order):
    payload = asdict(order) | {"hour": "pas un nombre"}

    response = client_with_model.post("/predict", json=payload)

    assert response.status_code == 422


def test_predict_rejects_a_missing_field(client_with_model, order):
    payload = asdict(order)
    del payload["distance_km"]

    response = client_with_model.post("/predict", json=payload)

    assert response.status_code == 422


# --- Authentification (ADR-0007) ---


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "mauvaise-cle"}, {"X-API-Key": ""}])
def test_predict_requires_a_valid_api_key(client_with_model, order, headers):
    client_with_model.headers.pop("X-API-Key")

    response = client_with_model.post("/predict", json=asdict(order), headers=headers)

    assert response.status_code == 401
    assert response.json() == {"code": "unauthorized", "message": "Clé d'API absente ou invalide"}


def test_unauthenticated_invalid_order_gets_401_not_422(client_with_model, order):
    """Sans clé, l'API ne révèle rien du format attendu."""
    client_with_model.headers.pop("X-API-Key")

    response = client_with_model.post("/predict", json={"hour": 42})

    assert response.status_code == 401


def test_empty_api_keys_refuses_everything(settings, fake_model, order):
    service = MLPredict(fake_model(0.8), threshold=0.5, model_version="test")
    client = TestClient(create_app(settings, predict_service=service), headers={"X-API-Key": ""})

    assert client.post("/predict", json=asdict(order)).status_code == 401


def test_health_routes_stay_public(client_with_model):
    client_with_model.headers.pop("X-API-Key")

    assert client_with_model.get("/health").status_code == 200
    assert client_with_model.get("/health/ready").status_code == 200


# --- Validation stricte et format des erreurs (ADR-0007) ---


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"hour": 42}, "hour"),
        ({"day_of_week": 7}, "day_of_week"),
        ({"weekend": 2}, "weekend"),
        ({"distance_km": -1}, "distance_km"),
        ({"weather": "tempete"}, "weather"),
        ({"champ_inconnu": 1}, "champ_inconnu"),
        ({"order_id": "x" * 65}, "order_id"),
    ],
)
def test_predict_rejects_out_of_contract_values(client_with_model, order, change, field):
    response = client_with_model.post("/predict", json=asdict(order) | change)

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_request"
    assert [detail["field"] for detail in body["details"]] == [field]


def test_predict_accepts_erp_categories(client_with_model, order):
    erp = {"weather": "rain", "delivery_zone": "suburb", "customer_type": "business"}

    assert client_with_model.post("/predict", json=asdict(order) | erp).status_code == 200


def test_unexpected_error_hides_internal_details(settings_with_key, order):
    class BrokenService:
        def predict(self, order):
            raise RuntimeError("chemin secret /srv/modele.joblib")

    app = create_app(settings_with_key, predict_service=BrokenService())
    client = TestClient(app, headers={"X-API-Key": API_KEY}, raise_server_exceptions=False)

    response = client.post("/predict", json=asdict(order))

    assert response.status_code == 500
    assert response.json() == {"code": "internal_error", "message": "Erreur interne"}


# --- Monitoring (ADR-0008) ---


def test_metrics_count_requests_and_predictions_by_model_version(client_with_model, order):
    client_with_model.post("/predict", json=asdict(order))

    client_with_model.headers.pop("X-API-Key")  # /metrics est public, comme /health
    text = client_with_model.get("/metrics").text

    assert 'livraison_predictions_total{model_version="test",decision="oui"} 1' in text
    assert 'livraison_http_requests_total{route="/predict",method="POST",status="200"} 1' in text
    assert "livraison_model_loaded 1" in text


def test_metrics_report_a_missing_model(client):
    assert "livraison_model_loaded 0" in client.get("/metrics").text


# --- Publication des commandes express (ADR-0015) ---


class RecordingPublisher(ExpressPublisherInterface):
    """Publieur factice : garde ce qui aurait été envoyé à RabbitMQ."""

    def __init__(self, error: Exception | None = None):
        self.published = []
        self.error = error

    def publish(self, order, prediction):
        if self.error:
            raise self.error
        self.published.append((order, prediction))


def client_publishing_to(publisher, settings, fake_model, probability=0.8):
    service = MLPredict(fake_model(probability), threshold=0.5, model_version="test")
    app = create_app(settings, predict_service=service, express_publisher=publisher)
    return TestClient(app, headers={"X-API-Key": API_KEY})


@pytest.mark.parametrize(("probability", "published"), [(0.8, 1), (0.2, 0)])
def test_only_express_orders_are_published(
    settings_with_key, fake_model, order, probability, published
):
    publisher = RecordingPublisher()

    client_publishing_to(publisher, settings_with_key, fake_model, probability).post(
        "/predict", json=asdict(order)
    )

    assert len(publisher.published) == published


def test_order_without_id_gets_one_in_response_and_message(settings_with_key, fake_model, order):
    publisher = RecordingPublisher()
    client = client_publishing_to(publisher, settings_with_key, fake_model)

    body = client.post("/predict", json=asdict(order) | {"order_id": None}).json()

    assert body["order_id"]
    assert publisher.published[0][1].order_id == body["order_id"]


def test_publication_failure_does_not_fail_the_prediction(settings_with_key, fake_model, order):
    publisher = RecordingPublisher(error=ConnectionError("RabbitMQ injoignable"))
    client = client_publishing_to(publisher, settings_with_key, fake_model)

    response = client.post("/predict", json=asdict(order))

    assert response.status_code == 200
    client.headers.pop("X-API-Key")
    assert 'livraison_express_publications_total{result="error"} 1' in client.get("/metrics").text
