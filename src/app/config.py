"""Configuration de l'application, lue depuis l'environnement.

Ce fichier implémente le principe « la configuration vient de l'environnement »
(12-factor) : aucun secret, aucune URL de base de données et aucun chemin de modèle
n'est écrit en dur dans le code métier. Les valeurs sont lues depuis l'environnement
ou depuis un fichier `.env` (voir `.env.example`), dans cet ordre de priorité.
"""

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration de l'application.

    Les noms de champs correspondent aux clés de `.env.example`. Avec
    `SettingsConfigDict(env_file=".env")`, pydantic lit les variables d'environnement
    en priorité sur le fichier `.env`. Une clé vide (`MODEL_THRESHOLD=`) prend la
    valeur par défaut.

    Elle est créée une seule fois par point d'entrée, puis passée aux classes qui en
    ont besoin : aucune classe métier ne lit la configuration elle-même.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
    )

    # Graine aléatoire
    random_seed: int = 42
    # Chemin du .joblib écrit par la cellule 41 du notebook.
    model_path: str = "notebooks/artifacts/express_delivery_model.joblib"
    # Seuil de décision qui transforme une probabilité en oui/non (cellule 31).
    model_threshold: float = 0.5
    # Clés acceptées dans l'en-tête X-API-Key de /predict, séparées par des virgules
    # (ADR-0007). Vide : /predict refuse toutes les requêtes (401).
    api_keys: str = ""
    # Serveur RabbitMQ du flux temps réel (ADR-0015), par exemple
    # `amqp://utilisateur:mot_de_passe@rabbitmq:5672/%2F`. Vide : rien n'est publié.
    rabbitmq_url: str = ""
    # DEBUG | INFO | WARNING | ERROR
    log_level: str = "INFO"
    # Format des logs (ADR-0010) : `text` lisible en dev, `json` pour Logstash et Kibana.
    log_format: Literal["text", "json"] = "text"
    # Dossier où chaque service écrit aussi ses logs JSON (`<service>.log`, avec rotation),
    # lu par Logstash. Vide : logs sur la sortie standard seulement.
    log_dir: str = ""
    # Version du modèle servi (provisoire, voir ADR-0002).
    model_version: str = "1.0.0"
    # Canary du modèle (ADR-0005) : part des commandes (0 à 100) prédite par le modèle de
    # `canary_model_path` au lieu de celui de `model_path`. 0 = canary désactivé.
    canary_percent: int = Field(default=0, ge=0, le=100)
    canary_model_path: str = "notebooks/artifacts/canary/express_delivery_model.joblib"
    canary_model_version: str = "canary"
    # Source des commandes de l'entraînement (ADR-0013) : `memory://` (données
    # synthétiques) ou `mongodb://hôte:27017/livraison_express` (commandes de l'ERP).
    training_source_url: str = "memory://"
    # Promotion (ADR-0014) : le nouveau modèle remplace le modèle en service seulement si
    # cette métrique, mesurée sur le même jeu de test, le dépasse d'au moins ce gain.
    promotion_metric: str = "f1_score"
    promotion_min_gain: float = 0.0
