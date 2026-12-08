"""Interface en ligne de commande : le point d'entrée non HTTP.

```bash
python -m src.app serve                      # démarre l'API
python -m src.app train                      # entraîne et sauvegarde le modèle
python -m src.app predict --file order.json  # prédiction en local, sans serveur
```

Pourquoi une CLI en plus de l'API ? Parce que toutes les opérations d'un projet ML ne
sont pas des requêtes HTTP : l'entraînement est ici un **job** (CI, cron),
pas un endpoint. Exposer un `POST /train` serait une erreur d'architecture :
n'importe qui pourrait consommer le CPU/GPU du service de prédiction.

Code de sortie : `0` = succès, `1` = échec. Un job en CI qui renvoie 0 après un
entraînement raté est un piège silencieux, d'où le `try/except` central de `main()`
qui journalise l'erreur complète et renvoie 1 (la trace part dans stderr, pas dans
un faux succès).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import traceback
from dataclasses import asdict
from pathlib import Path

from .config import Settings
from .core.core import configure_logging
from .domain.entities.order_entity import OrderEntity
from .infrastructure.implementation.tracing import configure_tracing, shutdown_tracing

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """On construit les arguments de la ligne de commande (`serve`, `train`, `predict`, `logisticien`)."""
    parser = argparse.ArgumentParser(
        prog="livraison_express",
        description="Outils du projet eligibilite-livraison-express.",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    serve = subcommands.add_parser("serve", help="Démarrer l'API de prédiction.")
    serve.add_argument(
        "--host", default="127.0.0.1", help="Adresse d'écoute (défaut : %(default)s)."
    )
    serve.add_argument(
        "--port", type=int, default=8000, help="Port d'écoute (défaut : %(default)s)."
    )

    subcommands.add_parser(
        "train",
        help="Entraîner le modèle et écrire ses artefacts (MODEL_PATH).",
    )

    predict = subcommands.add_parser(
        "predict",
        help="Prédire l'éligibilité d'une commande lue dans un fichier JSON.",
    )
    predict.add_argument(
        "--file",
        required=True,
        help="Fichier JSON contenant une commande (champs du schéma OrderFeatures).",
    )

    logistician = subcommands.add_parser(
        "logisticien",
        help="Démarrer l'interface du logisticien, qui consomme les commandes express (RabbitMQ).",
    )
    logistician.add_argument(
        "--host", default="127.0.0.1", help="Adresse d'écoute (défaut : %(default)s)."
    )
    logistician.add_argument(
        "--port", type=int, default=8090, help="Port d'écoute (défaut : %(default)s)."
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    """On renvoie les arguments de la ligne de commande vers les fonctions Python associées
    et on retourne un code (succès = 0, échec = 1).
    """
    args = build_parser().parse_args(argv)
    try:
        # La configuration est lue une seule fois, ici, puis transmise.
        settings = Settings()
        # Nom du service dans les logs (ADR-0010) et les traces (ADR-0009).
        service = {"serve": "api"}.get(args.command, args.command)
        configure_logging(settings, service)
        configure_tracing(service)
        if args.command == "serve":
            return _serve(args, settings)
        if args.command == "train":
            return _train(settings)
        if args.command == "predict":
            return _predict(args.file, settings)
        if args.command == "logisticien":
            return _logistician(args, settings)
    except KeyboardInterrupt:
        print("Interrompu.", file=sys.stderr)
        return 1
    except Exception:  # fin du processus : trace complète sur stderr, exit 1
        traceback.print_exc()
        return 1
    return 1  # Si aucune condition n'est réunie, on retourne un échec.


def _serve(args: argparse.Namespace, settings: Settings) -> int:
    """On lance l'API sur le port 8000 par défaut."""
    import uvicorn

    from .api.app import create_app

    uvicorn.run(create_app(settings), host=args.host, port=args.port)
    return 0


def _logistician(args: argparse.Namespace, settings: Settings) -> int:
    """Consomme la file des commandes express et sert la page du logisticien (ADR-0015)."""
    import uvicorn

    from .logistician.app import create_logistician_app
    from .logistician.express_order_consumer import ExpressOrderConsumer

    if not settings.rabbitmq_url:
        raise ValueError("RABBITMQ_URL est obligatoire pour l'interface du logisticien")
    consumer = ExpressOrderConsumer(settings.rabbitmq_url)
    consumer.start()
    uvicorn.run(create_logistician_app(consumer), host=args.host, port=args.port)
    return 0


def _train(settings: Settings) -> int:
    """Entrainement du modèle de machine learning."""
    from .core.core import build_training_service

    started_at = time.perf_counter()
    logger.info("Début de l'entraînement du modèle")
    result = build_training_service(settings).run()
    logger.info("Entraînement terminé avec succès en %.2f s", time.perf_counter() - started_at)
    # Dernière ligne de la sortie, en JSON : l'orchestrateur la lit pour savoir si le
    # modèle a changé et s'il faut redémarrer l'API (ADR-0014). Les traces partent avant,
    # pour qu'aucun log de leur envoi ne s'écrive après elle.
    shutdown_tracing()
    print(json.dumps(asdict(result)), flush=True)
    return 0


def _predict(file_path: str, settings: Settings) -> int:
    """Charger le modèle persisté puis prédire une commande JSON."""
    from .core.core import build_prediction_service

    payload = json.loads(Path(file_path).read_text(encoding="utf-8"))
    order = OrderEntity(**payload)
    predict_service = build_prediction_service(settings)

    if predict_service is None:
        print(
            f"Modèle indisponible ({settings.model_path}) : "
            "lancez `python -m src.app train` d'abord.",
            file=sys.stderr,
        )
        return 1

    prediction = predict_service.predict(order)
    print(json.dumps(asdict(prediction), ensure_ascii=False, indent=2))
    return 0
