"""Racine de composition : le seul endroit qui connaît les classes concrètes.

Chaque point d'entrée assemble uniquement ce dont il a besoin, à partir d'une
configuration reçue en paramètre :

- `build_prediction_service` pour l'API et la commande `predict` ;
- `build_training_service` pour la commande `train`, avec la source des commandes
  choisie par `build_order_repository`.

Les deux sont indépendants (ADR-0012) : l'API n'importe ni MLflow ni le code
d'entraînement. Changer d'implémentation (PostgreSQL, registre MLflow...) se fait
ici, sans toucher au reste du code.
"""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

from ..config import Settings
from ..domain.interface.express_publisher_interface import ExpressPublisherInterface
from ..domain.interface.order_repository_interface import OrderRepositoryInterface
from ..infrastructure.repository.file_model_repository import FileModelRepository
from .learning.canary_predict import CanaryPredict
from .learning.ml_predict import MLPredict

logger = logging.getLogger(__name__)

EXPERIMENT_NAME = "livraison-express"


def configure_logging(settings: Settings, service: str = "app") -> None:
    """Configure les logs d'un point d'entrée : niveau, format et fichier (ADR-0010).

    `service` (`api`, `train`, `logisticien`…) apparaît dans chaque ligne JSON et nomme
    le fichier de `LOG_DIR`. Rotation : 5 fichiers de 10 Mo au plus (RGPD.md).
    """
    from ..infrastructure.implementation.json_log_formatter import JsonLogFormatter

    text = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    json_formatter = JsonLogFormatter(service)
    console = logging.StreamHandler()
    console.setFormatter(json_formatter if settings.log_format == "json" else text)
    handlers: list[logging.Handler] = [console]
    if settings.log_dir:
        Path(settings.log_dir).mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            Path(settings.log_dir) / f"{service}.log",
            maxBytes=10_000_000,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(json_formatter)  # toujours JSON : c'est Logstash qui lit
        handlers.append(file_handler)
    logging.basicConfig(level=settings.log_level, handlers=handlers, force=True)
    # Bibliothèques très bavardes en DEBUG (connexions RabbitMQ, envoi des traces) : leurs
    # détails noieraient les logs de l'application dans Kibana.
    for noisy in ("pika", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def build_prediction_service(settings: Settings) -> MLPredict | CanaryPredict | None:
    """Charge le modèle enregistré. Retourne `None` s'il n'y en a pas encore.

    Avec `CANARY_PERCENT` > 0, charge aussi le modèle canary et répartit les commandes
    entre les deux (ADR-0005). Sans modèle canary, tout va au modèle stable.
    """
    model = FileModelRepository(settings.model_path).load()
    if model is None:
        logger.warning("Aucun modèle disponible (%s)", settings.model_path)
        return None
    stable = MLPredict(
        model,
        threshold=settings.model_threshold,
        model_version=settings.model_version,
    )
    if settings.canary_percent == 0:
        return stable

    canary_model = FileModelRepository(settings.canary_model_path).load()
    if canary_model is None:
        logger.warning(
            "CANARY_PERCENT=%d mais aucun modèle canary (%s) : tout va au modèle stable",
            settings.canary_percent,
            settings.canary_model_path,
        )
        return stable
    logger.info(
        "Canary actif : %d %% des commandes sur la version %s",
        settings.canary_percent,
        settings.canary_model_version,
    )
    canary = MLPredict(
        canary_model,
        threshold=settings.model_threshold,
        model_version=settings.canary_model_version,
    )
    return CanaryPredict(stable, canary, settings.canary_percent)


def build_express_publisher(settings: Settings) -> ExpressPublisherInterface | None:
    """Publication des commandes express dans RabbitMQ (ADR-0015), si `RABBITMQ_URL` est fixée."""
    if not settings.rabbitmq_url:
        logger.info("RABBITMQ_URL vide : les commandes express ne sont pas publiées")
        return None
    from ..infrastructure.implementation.rabbitmq_express_publisher import (
        RabbitMqExpressPublisher,
    )

    return RabbitMqExpressPublisher(settings.rabbitmq_url)


def build_order_repository(settings: Settings) -> OrderRepositoryInterface:
    """Choisit la source des commandes selon `TRAINING_SOURCE_URL` (ADR-0013)."""
    url = settings.training_source_url
    if url == "memory://":
        from ..infrastructure.implementation.dev.order_generator import generate_labeled_orders
        from ..infrastructure.repository.in_memory_order_repository import (
            InMemoryOrderRepository,
        )

        repository = InMemoryOrderRepository()
        for order, label in zip(*generate_labeled_orders(random_state=settings.random_seed)):
            repository.save(order, label)
        return repository
    if url.startswith(("mongodb://", "mongodb+srv://")):
        from ..infrastructure.repository.mongo_order_repository import MongoOrderRepository

        return MongoOrderRepository.from_url(url)
    raise ValueError("TRAINING_SOURCE_URL doit commencer par memory:// ou mongodb://")


def build_training_service(settings: Settings):
    """Assemble l'entraînement : source des commandes, pipeline, MLflow, fichier modèle."""
    # Imports locaux : seul l'entraînement en a besoin, l'API ne les charge jamais.
    from ..infrastructure.implementation.mlflow_tracker import MlflowTracker
    from .learning.chronological_train_test_splitter import ChronologicalTrainTestSplitter
    from .learning.ml_pipeline import MLPipeline
    from .learning.ml_trainer import MLTrainer
    from .learning.train_test_splitter import TrainTestSplitter
    from .promotion_policy import PromotionPolicy
    from .training_service import TrainingService

    # Commandes de l'ERP : test sur les plus récentes, pour comparer le nouveau modèle et
    # le modèle en service sur des commandes qu'aucun n'a vues (ADR-0013). En mémoire :
    # découpage aléatoire du notebook.
    splitter_class = (
        TrainTestSplitter
        if settings.training_source_url == "memory://"
        else ChronologicalTrainTestSplitter
    )
    trainer = MLTrainer(
        MLPipeline(random_seed=settings.random_seed).get_model_pipeline(),
        splitter_class(random_seed=settings.random_seed),
        MlflowTracker(EXPERIMENT_NAME),
    )
    return TrainingService(
        order_repository=build_order_repository(settings),
        trainer=trainer,
        model_repository=FileModelRepository(settings.model_path),
        model_version=settings.model_version,
        threshold=settings.model_threshold,
        promotion_policy=PromotionPolicy(
            metric=settings.promotion_metric,
            min_gain=settings.promotion_min_gain,
        ),
    )
