# livraison-express-lite

Prédiction de l'éligibilité d'une commande à la livraison express.

Une commande est décrite par sa distance, son poids, son montant, la météo, la zone de livraison, le type de client, etc. Un modèle scikit-learn (régression logistique) calcule une probabilité, puis un seuil la transforme en décision « oui » ou « non ». Le modèle est entraîné par une commande en ligne, puis servi par une API FastAPI.

Ce qui est en place :

| Brique | Mise en œuvre | Décision |
|---|---|---|
| Données d'entraînement | MongoDB des analystes, alimenté par l'ERP, lu en lecture seule. En dev : données synthétiques en mémoire ou MongoDB simulé | [ADR-0001](ADR.md), [ADR-0006](ADR.md), [ADR-0015](ADR.md) |
| Entraînement | `python -m app train` : le nouveau modèle (challenger) remplace le modèle en service (champion) seulement s'il fait mieux sur les mêmes commandes récentes. Runs suivis dans MLflow | [ADR-0002](ADR.md), [ADR-0014](ADR.md) |
| Orchestration | Airflow : réentraînement chaque nuit, s'il est arrivé assez de nouvelles commandes labellisées | [ADR-0016](ADR.md) |
| Service | API FastAPI protégée par clé d'API, canary du modèle à 90/10 (`CANARY_PERCENT`) | [ADR-0005](ADR.md), [ADR-0007](ADR.md) |
| Temps réel | RabbitMQ : l'API publie chaque commande éligible à l'express dans la file `commandes_express` ; l'interface du logisticien (`http://127.0.0.1:8090`) la consomme et garde chaque commande jusqu'à ce qu'elle soit préparée | [ADR-0017](ADR.md) |
| Observabilité | **Traceway**, tout-en-un : traces (OpenTelemetry), logs reliés aux traces, métriques, alertes et SLO. Performance du modèle dans MLflow (scores sur les données récentes, dérive des données) | [ADR-0008 à ADR-0011](ADR.md) |
| Déploiement | Docker Compose, un fichier par environnement (dev, test, prod), image de prod minimale | [ADR-0003](ADR.md), [ADR-0004](ADR.md) |
| CI/CD | GitHub Actions : Ruff, pytest (avec un vrai MongoDB), chargement du DAG Airflow, publication de l'image sur GitHub Container Registry | [CONTRIBUTING.md](CONTRIBUTING.md#cicd) |

## Documentation

| Document | Contenu |
|---|---|
| [ARCHITECTURE-livraison-express-lite.md](ARCHITECTURE-livraison-express-lite.md) | Organisation du code, flux de données, pipeline ML, API |
| [ADR.md](ADR.md) | Décisions d'architecture (stockage, MLflow, déploiement, sécurité, source des données, orchestration) |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Branches, commits, revue de code |
| [SECURITY.md](SECURITY.md) | Signaler une vulnérabilité |
| [BUDGET.md](BUDGET.md) | Estimation budgétaire détaillée : mémoire par conteneur, local, VPS, cloud managé, temps d'exploitation (décision : ADR-0012) |
| [RGPD.md](RGPD.md) | Données personnelles : registre du traitement, principes, décision automatisée, droits, AI Act (cartographie et architecture : ADR-0013) |

## Prérequis

- Python **3.13**
- Git

## Installation

```powershell
git clone https://github.com/Golem953/eligibilite-livraison-express.git
cd eligibilite-livraison-express

python -m venv .venv
.venv\Scripts\activate               # Linux / macOS : source .venv/bin/activate
pip install -r requirements-dev.txt
```

| Fichier | Contenu | Usage |
|---|---|---|
| `requirements.txt` | Ce dont l'application a besoin pour tourner, versions figées | Images Docker `test` et `prod` |
| `requirements-dev.txt` | `requirements.txt` + pytest, ruff et le MLflow complet (pour `mlflow ui`) | Poste de développement, image `dev` |

## Configuration

Copier `.env.example` en `.env`. Une clé laissée vide prend la valeur par défaut définie dans `src/app/config.py`.

| Variable | Défaut | Rôle |
|---|---|---|
| `MODEL_PATH` | `notebooks/artifacts/express_delivery_model.joblib` | Fichier du modèle écrit par `train` et lu par l'API |
| `MODEL_THRESHOLD` | `0.5` | Seuil de probabilité au-delà duquel la commande est éligible |
| `MODEL_VERSION` | `1.0.0` | Version renvoyée dans chaque prédiction |
| `CANARY_PERCENT` | `0` | Part des commandes (0 à 100) prédite par le modèle canary (ADR-0005). `0` = canary désactivé |
| `CANARY_MODEL_PATH` | `notebooks/artifacts/canary/express_delivery_model.joblib` | Fichier du modèle canary |
| `CANARY_MODEL_VERSION` | `canary` | Version renvoyée par les prédictions du modèle canary |
| `RANDOM_SEED` | `42` | Graine de la génération des données et de l'entraînement |
| `API_KEYS` | vide | Clés acceptées dans l'en-tête `X-API-Key` de `/predict`, séparées par des virgules. Vide : `/predict` répond 401 (ADR-0007) |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` ou `ERROR` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | vide | Adresse de Traceway (`http://traceway/api/otel`). Vide : aucune télémétrie envoyée (ADR-0008) |
| `OTEL_EXPORTER_OTLP_HEADERS` | vide | Jeton du projet Traceway : `Authorization=Bearer%20<jeton>` |

### MLflow

Chaque entraînement est enregistré dans MLflow. MLflow ne lit pas le fichier `.env` : ses variables se définissent dans le terminal, **avant** de lancer `train`.

```powershell
$env:MLFLOW_TRACKING_URI = "./mlruns"
$env:MLFLOW_ALLOW_FILE_STORE = "true"
```

Sous Linux / macOS : `export MLFLOW_TRACKING_URI=./mlruns MLFLOW_ALLOW_FILE_STORE=true`.

- Les runs sont alors écrits dans le dossier `mlruns/`, exclu de git.
- Sans `MLFLOW_TRACKING_URI`, MLflow crée une base SQLite `mlflow.db` dans le dossier courant.
- Sans `MLFLOW_ALLOW_FILE_STORE=true`, MLflow refuse le stockage dans `mlruns/`.

Pour consulter les runs dans le navigateur (MLflow complet, installé par `requirements-dev.txt`) :

```powershell
mlflow ui --backend-store-uri ./mlruns
```

Puis ouvrir http://127.0.0.1:5000.

### Variables d'environnement Docker (GitHub Environments)

Les fichiers `.env.dev`, `.env.test` et `.env.prod`, lus par `docker-compose.dev.yml`, `docker-compose.test.yml` et `docker-compose.prod.yml`, ne sont pas dans git. Leurs valeurs de référence sont conservées sur GitHub, dans les Environments `development`, `test` et `production` du dépôt (*Settings → Environments*) :

| Stockage GitHub | Quelles clés | Relisible ? |
|---|---|---|
| **Secrets** d'Environment | Les valeurs sensibles : mots de passe, clés, et `TRAINING_SOURCE_URL` (elle contient le mot de passe MongoDB) | Non : chiffrés, utilisables seulement par un workflow GitHub Actions |
| **Variables** d'Environment | Tout le reste : version de l'image, seuil du modèle, ports, planification… | Oui |

| Environment | Secrets | Variables |
|---|---|---|
| `development` | `API_KEYS`, `TRAINING_SOURCE_URL` | `API_PORT`, `CANARY_MODEL_VERSION`, `CANARY_PERCENT`, `LOG_LEVEL`, `MLFLOW_PORT`, `MODEL_THRESHOLD`, `MODEL_VERSION`, `RANDOM_SEED` |
| `test` | `API_KEYS`, `MONGO_ROOT_PASSWORD`, `MONGO_TRAINING_PASSWORD`, `MONGO_ETL_PASSWORD`, `RABBITMQ_PASSWORD` | `API_PORT`, `ETL_BATCH_SIZE`, `ETL_HISTORY_ORDERS`, `ETL_INTERVAL_SECONDS`, `ETL_LIVE_ORDER_LIMIT`, `LOG_LEVEL`, `MLFLOW_PORT`, `MODEL_THRESHOLD`, `MODEL_VERSION`, `RANDOM_SEED` |
| `production` | `API_KEYS`, `TRAINING_SOURCE_URL`, `RABBITMQ_PASSWORD`, `TRACEWAY_TOKEN`, `TRACEWAY_ADMIN_PASSWORD`, `TRACEWAY_JWT_SECRET`, `AIRFLOW_ADMIN_PASSWORD`, `AIRFLOW_DB_PASSWORD`, `AIRFLOW_FERNET_KEY`, `AIRFLOW_JWT_SECRET`, `AIRFLOW_API_SECRET_KEY` | `AIRFLOW_PORT`, `API_PORT`, `APP_VERSION`, `CANARY_MODEL_VERSION`, `CANARY_PERCENT`, `LOG_LEVEL`, `MLFLOW_PORT`, `MODEL_THRESHOLD`, `MODEL_VERSION`, `PROMOTION_METRIC`, `PROMOTION_MIN_GAIN`, `RANDOM_SEED`, `RETRAIN_MIN_NEW_ORDERS`, `RETRAIN_SCHEDULE` |

Pour lancer un environnement sur un poste, copiez son modèle et remplissez-le avec les variables de l'Environment GitHub et les secrets transmis par l'équipe (un secret GitHub ne se relit jamais) :

```powershell
Copy-Item .env.prod.example .env.prod   # tel quel sur un poste ; secrets à changer sur un serveur
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

Même chose avec `.env.test.example` (→ `.env.test`). En dev, `.env.dev` peut rester presque vide : chaque clé a une valeur par défaut, sauf `API_KEYS`. Sans leurs secrets, Compose refuse de démarrer en test et en prod.

## Utilisation

Toutes les commandes se lancent **depuis la racine du dépôt**, environnement virtuel activé.

### 1. Entraîner le modèle

```powershell
python -m src.app train
```

L'entraînement génère 6000 commandes synthétiques, entraîne le pipeline (split 80/20 stratifié), enregistre un run MLflow, puis écrit trois fichiers dans le dossier de `MODEL_PATH` :

- `express_delivery_model.joblib` : le pipeline entraîné ;
- `metrics.json` : accuracy, precision, recall, f1, ROC AUC ;
- `features.json` : la liste et l'ordre des variables.

Chaque entraînement remplace les fichiers précédents. La commande renvoie le code 0 en cas de succès, 1 en cas d'échec.

### 2. Prédire une commande sans serveur

```powershell
python -m src.app predict --file order.json
```

```json
{
  "express_eligible": true,
  "decision": "oui",
  "probability": 0.9377,
  "model_version": "1.0.0",
  "prediction_timestamp": "2026-10-26T13:29:04.016464+00:00"
}
```

### 3. Démarrer l'API

```powershell
python -m src.app serve                # http://127.0.0.1:8000
python -m src.app serve --port 8080
```

L'API charge le modèle une seule fois au démarrage. Après un nouvel entraînement, il faut la redémarrer pour servir le nouveau modèle. Si aucun modèle n'existe, elle démarre quand même et répond 503 sur `/health/ready` et `/predict`.

La documentation interactive est disponible sur http://127.0.0.1:8000/docs.

## Routes de l'API

| Route | Rôle | Réponses |
|---|---|---|
| `GET /health` | Le processus est vivant | 200 |
| `GET /health/ready` | Le modèle est chargé | 200, ou 503 si aucun modèle |
| `POST /predict` | Prédit l'éligibilité d'une commande. En-tête `X-API-Key` obligatoire | 200, 401 sans clé valide, 422 si la commande est invalide, 503 si aucun modèle |

Exemple d'appel avec le fichier `order.json` du dépôt :

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/predict `
  -Headers @{ "X-API-Key" = "<une clé de API_KEYS>" } `
  -ContentType "application/json" -InFile order.json
```

```bash
curl -X POST http://127.0.0.1:8000/predict -H "X-API-Key: <une clé de API_KEYS>"   -H "Content-Type: application/json" -d @order.json
```

### Suivre les commandes express en temps réel (logisticien)

Chaque commande jugée éligible par `/predict` est publiée dans la file RabbitMQ `commandes_express`. Le service `logisticien` la consomme et l'affiche sur `http://127.0.0.1:8090` : une commande y reste jusqu'au clic sur « Préparée », même si la page ou le service redémarre. Les deux services démarrent avec le compose :

```powershell
docker compose -f docker-compose.dev.yml --env-file .env.dev up -d --build api rabbitmq logisticien
```

Sans Docker : `python -m src.app logisticien` (avec `RABBITMQ_URL`). L'interface de gestion de RabbitMQ, avec l'état de la file, est sur `http://127.0.0.1:15672` (utilisateur `livraison`).

### Observabilité : Traceway, tout-en-un

Traceway reçoit les **traces, logs et métriques** de l'API, du logisticien et de l'entraînement, les relie par `trace_id`, et porte les **alertes et les SLO** (ADR-0008 à ADR-0011). Il tourne en prod, et en dev avec le profil `monitoring`. En dev, fixez `OTEL_EXPORTER_OTLP_ENDPOINT=http://traceway/api/otel` dans `.env.dev` pour envoyer la télémétrie :

```powershell
docker compose -f docker-compose.dev.yml --env-file .env.dev --profile monitoring up -d --build
```

Interface : `http://127.0.0.1:8100`, compte administrateur `admin@livraison-express.example` (mot de passe `TRACEWAY_ADMIN_PASSWORD`, `dev-local-admin` en dev). Le compte et le projet sont créés au premier démarrage, à partir des secrets.

| Ce qu'on y voit | Où |
|---|---|
| Une commande suivie de `/predict` jusqu'au clic « Préparée » du logisticien, en diagramme de Gantt ; les étapes de chaque entraînement | *Traces* |
| Les logs de l'API, du logisticien et de l'entraînement, et ceux d'une trace donnée | *Logs*, ou le panneau *Logs* d'une trace |
| Trafic, erreurs et latence de chaque route ; prédictions par version du modèle ; probabilités ; publications RabbitMQ | *Endpoints*, *Dashboards* |
| SLO de `/predict` (disponibilité ≥ 99,5 %, latence p95 < 200 ms) et alertes | *SLOs*, *Alerts* |

La performance du modèle (scores sur les commandes récentes, dérive des données `drift_psi_*`) est dans MLflow (`http://127.0.0.1:5000`).

### Format d'une commande

| Champ | Type | Exemple |
|---|---|---|
| `hour` | entier, heure de la commande | `14` |
| `day_of_week` | entier, 0 = lundi | `2` |
| `weekend` | 0 ou 1 | `0` |
| `distance_km` | décimal | `3.5` |
| `order_value_eur` | décimal | `89.9` |
| `weight_kg` | décimal | `2.4` |
| `stock_available` | 0 ou 1 | `1` |
| `preparation_time_min` | décimal | `18` |
| `carrier_capacity` | décimal positif (de 0 à 1 en dev, de 5 à 50 dans l'ERP) | `0.85` |
| `weather` | `normal`, `pluie`, `neige`, `orage` (dev) ou `clear`, `rain`, `wind`, `snow` (ERP) | `"normal"` |
| `delivery_zone` | `centre`, `proche_banlieue`, `banlieue`, `rurale` (dev) ou `centre`, `suburb`, `rural` (ERP) | `"centre"` |
| `customer_type` | `standard`, `premium` (dev) ou `individual`, `business` (ERP) | `"premium"` |
| `order_id` | texte de 1 à 64 caractères, facultatif | `"CMD-0001"` |

`order_id` identifie la commande mais n'est pas utilisé par le modèle. Un champ inconnu, une valeur hors bornes ou une catégorie inconnue donnent une erreur 422 au format `{code, message, details}`.

## Structure du dépôt

```text
src/app/
├── __main__.py              point d'entrée python -m
├── cli.py                   commandes serve, train, predict, logisticien
├── config.py                configuration lue depuis l'environnement et .env
├── api/                     API FastAPI (app.py) et validation des commandes (order_request.py)
├── logistician/             interface du logisticien et consommateur RabbitMQ
├── core/
│   ├── core.py              racine de composition : assemble l'API et l'entraînement
│   ├── training_service.py  cas d'usage « entraîner le modèle »
│   ├── promotion_policy.py  challenger contre champion
│   ├── training_result.py   résultat d'un entraînement
│   └── learning/            pipeline, entraînement, prédiction, canary, dérive (PSI)
├── domain/
│   ├── entities/            commande, prédiction, model card (un fichier par classe)
│   └── interface/           interfaces (ABC) : *_interface.py
└── infrastructure/
    ├── repository/          implémentations des repositories : mémoire, MongoDB, fichier
    └── implementation/      MLflow, RabbitMQ, télémétrie (Traceway), générateur de dev
airflow/                     image Airflow, DAG de réentraînement et son test de chargement
etl_simulator/               ETL simulé : génération et labellisation des commandes (dev, test)
docker/                      configuration des services (comptes MongoDB de test)
notebooks/                   notebook d'exploration d'origine
order.json                   exemple de commande
tests/                       tests pytest
.github/workflows/           CI (ci.yml), CD (cd.yml), release (release.yml), origine des commits de main (origine.yml)
```

## Qualité du code

Le linter [Ruff](https://docs.astral.sh/ruff/) et les tests [pytest](https://docs.pytest.org/) sont installés par `requirements-dev.txt` :

```powershell
ruff check .
pytest
```

| Tests | Ce qu'ils vérifient |
|---|---|
| `test_order_feature.py` | Le contrat des variables du modèle : mêmes colonnes, même ordre, `order_id` exclu |
| `test_order_generator.py` | Le générateur de données : reproductible, labels binaires, identifiants uniques |
| `test_ml_predict.py` | La décision selon le seuil, l'arrondi de la probabilité, la version et l'horodatage |
| `test_api.py` | Les routes, les statuts 200/401/422/500/503, la clé d'API, la validation stricte, le contrat de réponse de `/predict`, et l'isolation de l'API (elle n'importe ni MLflow ni le code d'entraînement) |
| `test_training.py` | L'entraînement et ses métriques, le service d'entraînement, les stockages du modèle et des commandes, puis l'assemblage complet de bout en bout |
| `test_promotion.py` | Le réentraînement : le challenger ne remplace le champion que s'il est meilleur sur le même jeu de test |
| `test_canary_predict.py` | Le canary : répartition 90/10 stable par `order_id`, `order_id` généré s'il manque, canary absent = modèle stable seul |
| `test_order_repository.py` | Le contrat commun des repositories de commandes, mémoire et MongoDB |
| `test_etl_labeler.py` | L'ETL simulé en mode `label` : labellisation des commandes écrites par l'ERP |
| `test_express_streaming.py` | Le flux temps réel : publication dans RabbitMQ, consommation, interface du logisticien |
| `test_observability.py` | La télémétrie : traces, logs reliés par `trace_id`, métriques métier, dérive (PSI) |

Les tests MongoDB et RabbitMQ tournent sur de vrais serveurs si `TEST_MONGO_URL` et `TEST_RABBITMQ_URL` sont définies (en CI : services du job), et sont sautés sinon.

Les classes reçoivent leurs dépendances au lieu de les créer : les tests leur passent un modèle ou un tracker MLflow factice. Ils sont rapides et ne dépendent pas d'un entraînement préalable.

## CI/CD

GitHub Actions lance la CI (Ruff, pytest, build de l'image) sur toutes les branches entre `dev` et `main` : à chaque push sur `dev`, `release/*` et `hotfix/*`, et à chaque pull request vers `dev` ou `main`. La fusion d'une release dans `main` publie l'image de production sur GitHub Container Registry, sans la déployer. Le détail est dans [CONTRIBUTING.md](CONTRIBUTING.md#cicd).

## Image Docker : optimisation et sécurité

Les commandes de lancement par environnement sont dans [CONTRIBUTING.md](CONTRIBUTING.md#images-docker).

### Optimisation

| Mesure | Effet |
|---|---|
| Image de base `python:3.13-slim` | Debian minimale, sans compilateurs ni outils superflus |
| Build multi-étapes (`dev`, `test`, `prod`) | Les images `test` et `prod` ne contiennent ni les tests, ni les outils de développement, ni la documentation |
| `requirements.txt` limité à ce que le code importe | 55 paquets au lieu de 94 : `mlflow-skinny` remplace le MLflow complet (sans serveur Flask, `pyarrow`, `matplotlib`, `sqlalchemy`…) |
| Dépendances installées avant la copie du code | Une modification du code ne relance pas `pip install`, qui reste en cache |
| `PIP_NO_CACHE_DIR`, `PYTHONDONTWRITEBYTECODE` | Ni cache pip, ni fichiers `.pyc` dans l'image |
| `.dockerignore` | `.git`, `.venv`, notebooks, modèles et secrets n'entrent pas dans le contexte de build |

Image `prod` mesurée avant et après la réduction des dépendances :

| | Avant | Après |
|---|---|---|
| Taille sur disque | 1,26 Go | 790 Mo (−37 %) |
| Taille compressée (téléchargée depuis un registre) | 272 Mo | 168 Mo (−38 %) |
| Paquets Python | 94 | 55 |

L'essentiel de ce qui reste vient de `scipy`, `pandas`, `scikit-learn` et `numpy`, indispensables au modèle.

### Sécurité

**Dans l'image (`Dockerfile`) :**

- **Utilisateur non-root** `appuser` (UID 1000, sans dossier personnel ni shell de connexion) dans `test` et `prod`.
- **Code en lecture seule pour l'application** : il est copié par root, avant le passage à `appuser`.
- **pip retiré** des images `test` et `prod` : il n'y sert plus, et embarque ses propres copies vulnérables d'`urllib3` et `msgpack`.
- **Image de base figée** par version exacte et empreinte (`python:3.13.18-slim@sha256:…`) : deux builds produisent la même image.
- **Aucun secret** : `.env` est exclu par `.dockerignore`, aucun mot de passe dans `ENV`.

**Au lancement (`docker-compose.dev.yml`, `docker-compose.test.yml`, `docker-compose.prod.yml`), pour tous les services :**

- **Système de fichiers en lecture seule** (`read_only`) : seuls le volume `/data` et `/tmp` sont modifiables.
- **Aucune capacité Linux** (`cap_drop: ALL`) ; `init-volume` ne récupère que `CHOWN`.
- **Pas d'élévation de privilèges** (`no-new-privileges`).
- **Ports publiés uniquement sur `127.0.0.1`**.
- **MLflow lancé avec l'UID 1000**, alors que son image officielle tourne en root par défaut.

**Analyse des vulnérabilités** avec [Trivy](https://trivy.dev/), image `prod` :

| | Avant | Après |
|---|---|---|
| Paquets Python | 8 (dont 5 HIGH) | 0 |
| Paquets Debian de l'image de base | 164 (dont 44 HIGH) | 164 (dont 44 HIGH) |
| CRITICAL | 0 | 0 |

Les vulnérabilités restantes concernent des paquets Debian (`util-linux`, `systemd`, `ncurses`, `perl`) pour lesquels aucun correctif n'est encore publié. Elles disparaîtront en mettant à jour la version figée de l'image de base quand Debian les corrigera.

Pour relancer l'analyse :

```powershell
docker build --target prod -t livraison-express:prod .
docker image save livraison-express:prod -o image.tar
docker run --rm -v "${PWD}:/scan" aquasec/trivy:0.58.1 image --input /scan/image.tar --scanners vuln --severity HIGH,CRITICAL
```

## Contribuer

Voir [CONTRIBUTING.md](CONTRIBUTING.md) et le [code de conduite](CODE_OF_CONDUCT.md).

## Licence

Distribué sous licence MIT. Voir [LICENSE](LICENSE).
