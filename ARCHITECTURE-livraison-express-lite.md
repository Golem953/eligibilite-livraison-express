# Architecture logicielle de `livraison-express-lite`

> **Objectif**
>
> Comprendre comment ce projet transforme un prototype de Machine Learning en petite application exploitable : organisation du code, circulation des données, entraînement, chargement du modèle, API HTTP, configuration, tests et principes de conception.

---

## 1. Résumé en une minute

`livraison-express-lite` prédit si une commande peut bénéficier d'une livraison express. Une commande est décrite par des variables numériques et catégorielles : distance, poids, météo, zone de livraison, capacité du transporteur, etc.

| Usage | Entrée | Résultat | Point d'entrée |
|---|---|---|---|
| Entraînement | commandes labellisées (MongoDB des analystes, ou synthétiques en dev) | pipeline, métriques et artefacts | `python -m app train`, lancé chaque nuit par Airflow |
| Prédiction | une commande JSON | probabilité, décision oui/non, version et horodatage | API `POST /predict` ou CLI |

Le principe essentiel est la séparation entre **entraîner** et **servir** : l'API ne réentraîne pas le modèle lorsqu'elle démarre ; elle charge un modèle produit par un job d'entraînement.

```mermaid
flowchart LR
    A[Commande] --> B[OrderEntity]
    B --> C[DataFrame de features]
    C --> D[Pipeline scikit-learn]
    D --> E[Probabilité]
    E --> F{probabilité >= seuil ?}
    F -->|oui| G[Éligible]
    F -->|non| H[Non éligible]
```

### Composants déployés

Les composants de la prod (`docker-compose.prod.yml`) et ceux avec lesquels elle échange. Le détail de chaque choix est dans [ADR.md](ADR.md).

```mermaid
flowchart LR
    subgraph SI["SI de l'entreprise (externe)"]
        ERP[ERP]
        MONGO[("MongoDB des analystes<br/>commandes + label")]
        LAB["Labelliseur simulé<br/>etl_simulator MODE=label"]
        ERP -->|commandes, sens unique| MONGO
        LAB -->|express_eligible| MONGO
    end

    subgraph PROD["Machine de prod : docker-compose.prod.yml"]
        AF["Airflow<br/>DAG retrain_express_model<br/>chaque nuit"]
        AFDB[("PostgreSQL<br/>métadonnées Airflow")]
        PX["docker-proxy"]
        TRAIN["train<br/>image de l'application"]
        VOL[("volume app_data<br/>modèle .joblib + runs MLflow")]
        MLF["MLflow UI"]
        API["API FastAPI<br/>/predict · /health"]
        TW["Traceway<br/>traces, logs, métriques,<br/>alertes et SLO"]
        AF --- AFDB
        AF -->|lance, puis redémarre l'API si promu| PX
        PX --> TRAIN
        PX --> API
        TRAIN -->|lecture seule| MONGO
        TRAIN -->|challenger promu s'il bat le champion| VOL
        MLF --> VOL
        API -->|charge le modèle au démarrage| VOL
        API -.->|OTLP| TW
        TRAIN -.->|OTLP| TW
        LOGI -.->|OTLP| TW
        RMQ[("RabbitMQ<br/>file commandes_express")]
        LOGI["Interface du logisticien<br/>:8090"]
        API -->|publie les commandes express| RMQ
        RMQ -->|consommées jusqu'à préparation| LOGI
    end

    GHCR[("GitHub Container Registry<br/>image APP_VERSION")]
    CLIENT["Client<br/>en-tête X-API-Key"]

    GHCR -.->|docker compose up| API
    GHCR -.-> TRAIN
    CLIENT -->|POST /predict| API
```

| Composant | Rôle | Décision |
|---|---|---|
| MongoDB des analystes | Seule source des commandes labellisées, alimentée par l'ERP dans un seul sens. Lue en lecture seule | ADR-0001, ADR-0006, ADR-0015 |
| Labelliseur simulé | Joue le résultat réel des livraisons, que l'ERP simulé n'envoie pas | ADR-0015 |
| Airflow, `train` | Réentraînement nocturne par lot ; le nouveau modèle ne remplace le champion que s'il fait mieux | ADR-0014, ADR-0016 |
| Volume `app_data`, MLflow | Modèle servi et historique des entraînements | ADR-0002 |
| API | Prédiction (clé d'API, validation stricte, canary 90/10), publication des commandes express, métriques | ADR-0005, ADR-0007, ADR-0008 |
| RabbitMQ, interface du logisticien | Flux temps réel : chaque commande express reste dans la file jusqu'à ce que le logisticien l'ait préparée | ADR-0017 |
| Traceway | Observabilité tout-en-un : traces de bout en bout (de `/predict` au logisticien, et des entraînements), logs reliés aux traces par `trace_id`, métriques, alertes et SLO | ADR-0008 à ADR-0011 |
| MLflow | Performance du modèle et dérive des données, à chaque entraînement | ADR-0002, ADR-0011 |
| GitHub Container Registry | Images publiées par la CD | ADR-0003 |

En dev, `docker-compose.dev.yml` lance l'API et MLflow, avec des commandes synthétiques en mémoire, ou un MongoDB et un ETL simulés (profil `etl`), et Traceway (profil `monitoring`). En test, `docker-compose.test.yml` reproduit la prod avec un MongoDB de test alimenté par l'ETL simulé.

---

## 2. Périmètre et coexistence de deux packages

Le dépôt contient un répertoire Python :

```text
src/
└── app/                      # version corrigée minimale du projet
```

Ce document décrit  `src/app/`.

---

## 3. Arborescence

```text
src/app/
├── __init__.py
├── __main__.py                  # point d'entrée python -m
├── cli.py                       # serve, train, predict, logisticien
├── config.py                    # configuration par environnement
├── domain/
│   ├── entities/
│   │   ├── order_entity.py      # commande
│   │   ├── prediction_entity.py # prédiction
│   │   └── model_entity.py      # model card
│   └── interface/               # interfaces (ABC)
│       ├── order_repository_interface.py
│       ├── model_repository_interface.py
│       ├── experiment_tracker_interface.py
│       └── express_publisher_interface.py
├── core/
│   ├── core.py                  # racine de composition
│   ├── training_service.py      # cas d'usage « entraîner le modèle »
│   ├── promotion_policy.py      # challenger contre champion
│   ├── training_result.py       # résultat d'un entraînement
│   └── learning/
│       ├── ml_pipeline.py       # prétraitement + classifieur
│       ├── ml_predict.py        # prédiction
│       ├── canary_predict.py    # canary 90/10 entre deux modèles
│       ├── ml_trainer.py        # entraînement et métriques
│       ├── data_drift.py        # dérive des données (PSI)
│       ├── order_feature.py     # contrat des features
│       ├── train_test_splitter.py
│       └── chronological_train_test_splitter.py
├── infrastructure/
│   ├── repository/              # implémentations des repositories
│   │   ├── in_memory_order_repository.py
│   │   ├── mongo_order_repository.py
│   │   └── file_model_repository.py
│   └── implementation/
│       ├── mlflow_tracker.py    # suivi des entraînements avec MLflow
│       ├── rabbitmq_express_publisher.py  # publication des commandes express
│       ├── telemetry.py         # traces, logs et métriques vers Traceway
│       └── dev/
│           └── order_generator.py
├── api/
│   ├── app.py                   # FastAPI et endpoints
│   └── order_request.py         # validation stricte des commandes
└── logistician/
    ├── app.py                   # interface du logisticien
    └── express_order_consumer.py  # consommateur RabbitMQ
```

| Couche | Question | Exemples |
|---|---|---|
| `domain` | Qu'est-ce qu'une commande ou prédiction, et de quoi l'application a-t-elle besoin ? | `OrderEntity`, `PredictionEntity`, interfaces |
| `core/learning` | Comment transformer les données et utiliser le modèle ? | `MLPipeline`, `MLPredict` |
| `infrastructure` | Où sont les données et l'artefact ? | mémoire, MongoDB, fichier Joblib, MLflow, RabbitMQ |
| `api` | Comment exposer le service HTTP ? | FastAPI, `/predict` |
| `cli` | Comment lancer un job ou une prédiction ? | `serve`, `train`, `predict`, `logisticien` |
| `config` | Comment changer le comportement sans modifier le code ? | `.env`, variables |

---

## 4. Architecture en couches

```mermaid
flowchart TB
    API[api/app.py<br/>FastAPI]
    CLI[cli.py<br/>CLI]
    CORE[core.py<br/>composition]
    LEARNING[core/learning<br/>pipeline, train, predict]
    DOMAIN[domain<br/>entités métier]
    INFRA[infrastructure<br/>mémoire et fichiers]
    CONFIG[config.py<br/>Settings]
    CLI --> CORE
    API --> CORE
    CORE --> LEARNING
    CORE --> INFRA
    LEARNING --> DOMAIN
    CORE --> DOMAIN
    INFRA --> DOMAIN
    API --> DOMAIN
    CORE --> CONFIG
    CLI --> CONFIG
```

Une couche de haut niveau ne devrait pas connaître plus que nécessaire les détails techniques d'une couche de bas niveau. `domain` est indépendant de FastAPI, pandas, Joblib et MLflow : il ne contient que les entités (`domain/entities/`) et les interfaces (`domain/interface/`), une classe par fichier. Seule la racine de composition `core.py` connaît les implémentations, et seuls les points d'entrée (`cli.py`, `api/app.py`) lisent la configuration.

---

## 5. Les objets métier

### `OrderEntity`

`domain/entities/order_entity.py` définit une commande sous forme de `dataclass(frozen=True)`.

| Catégorie | Champs |
|---|---|
| Temps | `hour`, `day_of_week`, `weekend` |
| Quantitatif | `distance_km`, `order_value_eur`, `weight_kg`, `preparation_time_min`, `carrier_capacity` |
| Disponibilité | `stock_available` |
| Catégoriel | `weather`, `delivery_zone`, `customer_type` |
| Identification | `order_id` facultatif à la création |

`order_id` identifie une commande mais ne doit pas influencer le modèle : il n'est donc pas une feature.

### `PredictionEntity`

Une prédiction contient :

```text
express_eligible       bool       valeur machine
decision               str        "oui" ou "non"
probability            float      score entre 0 et 1
model_version          str        modèle utilisé
prediction_timestamp   str        date ISO avec fuseau
```

La probabilité et la décision sont différentes : `0.51` et `0.99` peuvent toutes deux donner « oui » avec un seuil de `0.5`, mais ne représentent pas le même niveau de confiance.

### `ModelEntity`

Cette *model card* rassemble les métadonnées utiles pour expliquer un artefact : type du modèle, tâche, cible, features, seuil, métriques, version et date d'entraînement. Elle accompagne le fichier `.joblib`.

---

## 6. Données synthétiques

`order_generator.py` génère des commandes sans base de données externe. Une graine aléatoire (`42` par défaut) rend le résultat reproductible.

```mermaid
flowchart LR
    S[Graine 42] --> G[Génération aléatoire]
    G --> X[Features]
    X --> R[Score métier simulé]
    R --> P[Sigmoïde]
    P --> Y[Label express_eligible]
    X --> O[OrderEntity]
    Y --> L[labels]
    O --> T[Entraînement]
    L --> T
```

Le générateur prend en compte distance, préparation, poids, zone, météo, stock, capacité, client premium, week-end et heure. Ce n'est pas une vérité métier réelle : c'est une **source de données pédagogique**.

`generate_labeled_orders()` retourne `(orders, labels)` pour l'entraînement.

La cible ne doit pas devenir une feature : sinon le modèle reçoit directement la réponse qu'il doit prédire.

---

## 7. Contrat des features

`order_feature.py` centralise `FEATURE_COLUMNS`, `NUMERIC_FEATURES`, `CATEGORICAL_FEATURES` et `orders_to_dataframe()`.

```python
FEATURE_COLUMNS = [
    "hour", "day_of_week", "weekend", "distance_km",
    "order_value_eur", "weight_kg", "stock_available",
    "preparation_time_min", "carrier_capacity", "weather",
    "delivery_zone", "customer_type",
]
```

La conversion est faite à la frontière de l'apprentissage :

```text
OrderEntity
  └─ attributs de FEATURE_COLUMNS
       └─ DataFrame avec le même ordre de colonnes
            └─ Pipeline scikit-learn
```

> **Piège fréquent :** renommer `distance_km` dans un seul endroit crée une divergence entre API, entraînement et prédiction. Les features sont un contrat.

---

## 8. Pipeline Machine Learning

`MLPipeline.get_model_pipeline()` construit deux étapes principales :

```mermaid
flowchart LR
    A[DataFrame] --> B[ColumnTransformer]
    B --> N[Numériques<br/>imputation médiane<br/>standardisation]
    B --> C[Catégorielles<br/>modalité fréquente<br/>one-hot]
    N --> D[Vecteur final]
    C --> D
    D --> E[LogisticRegression]
    E --> F[Classe ou probabilité]
```

### Variables numériques

Les valeurs manquantes sont remplacées par la médiane, puis les colonnes sont standardisées. Cela permet de traiter ensemble kilomètres, euros, minutes, poids, etc.

### Variables catégorielles

Les valeurs manquantes sont remplacées par la modalité la plus fréquente, puis `OneHotEncoder(handle_unknown="ignore")` produit des colonnes binaires. Une catégorie inconnue en production ne fait donc pas nécessairement planter la prédiction.

### Classifieur

Le classifieur est une `LogisticRegression` :

- `max_iter=1000` laisse davantage d'itérations pour converger ;
- `class_weight="balanced"` compense un déséquilibre possible des classes ;
- `random_state` vient de la configuration.

Une pipeline unique garantit que les mêmes transformations sont appliquées à l'entraînement et à la prédiction.

---

## 9. Entraînement, évaluation et artefacts

`TrainTestSplitter` vérifie que le nombre de commandes correspond au nombre de labels, construit le DataFrame, puis réalise un split 80/20 stratifié.

`TrainingService.run()` orchestre un entraînement, et `MLTrainer.train()` entraîne et évalue :

```mermaid
sequenceDiagram
    participant TS as TrainingService
    participant R as OrderRepositoryInterface
    participant T as MLTrainer
    participant S as Splitter
    participant P as Pipeline
    participant K as ExperimentTrackerInterface
    participant F as ModelRepositoryInterface
    TS->>R: get_training_data()
    R-->>TS: orders, labels
    TS->>T: train(orders, labels)
    T->>S: split(...)
    S-->>T: train et test
    T->>P: fit(train), predict(test), predict_proba(test)
    T->>K: log_run(paramètres, métriques, modèle)
    K-->>T: run_id
    T-->>TS: run_id, métriques
    TS->>F: save(pipeline, model_card)
```

`MLTrainer` ne connaît pas MLflow : il passe par l'interface `ExperimentTrackerInterface`, implémentée par `MlflowTracker`. Les tests lui passent un tracker factice.

| Métrique | Question |
|---|---|
| Accuracy | Quelle proportion totale est correcte ? |
| Precision | Parmi les « oui », combien sont réellement positifs ? |
| Recall | Parmi les positifs réels, combien sont retrouvés ? |
| F1 | Quel compromis entre precision et recall ? |
| ROC AUC | Le classement des positifs devant les négatifs est-il bon ? |

Les artefacts sont :

```text
MODEL_PATH/express_delivery_model.joblib   # pipeline entraînée
MODEL_PATH/metrics.json                     # métriques
MODEL_PATH/features.json                    # colonnes et ordre
```

Dans la version lite, `MODEL_PATH` vaut par défaut `notebooks/artifacts/express_delivery_model.joblib`.

---

## 10. Prédiction

`MLPredict.predict()` :

1. convertit une `OrderEntity` en DataFrame d'une ligne ;
2. appelle `predict_proba()` ;
3. récupère la probabilité de la classe positive ;
4. compare au `model_threshold` ;
5. construit une `PredictionEntity`.

```python
probability = float(model.predict_proba(input_df)[0, 1])
eligible = probability >= threshold
decision = "oui" if eligible else "non"
```

Le seuil n'est pas le modèle. Le modèle produit un score ; le seuil traduit ce score en décision opérationnelle. On peut donc ajuster le seuil sans réentraîner immédiatement.

---

## 11. Repositories et inversion de dépendance

Les interfaces de `domain/interface/` décrivent seulement les opérations dont l'application se sert.

| Interface | Méthodes | Implémentation lite | Limite |
|---|---|---|---|
| `OrderRepositoryInterface` | `save()`, `get()`, `get_training_data()` | dictionnaire en mémoire ; collection MongoDB des analystes (ADR-0015) | en mémoire : données perdues au redémarrage et non partagées |
| `ModelRepositoryInterface` | `save()`, `load()` | fichier local via Joblib | pas de registre complet ni de rollback |
| `ExperimentTrackerInterface` | `log_run()` | MLflow | — |

```mermaid
flowchart TB
    APP[TrainingService, MLTrainer]
    OR[OrderRepositoryInterface<br/>interface]
    MR[ModelRepositoryInterface<br/>interface]
    ET[ExperimentTrackerInterface<br/>interface]
    IM[InMemoryOrderRepository]
    MO[MongoOrderRepository]
    FM[FileModelRepository]
    MT[MlflowTracker]
    APP --> OR
    APP --> MR
    APP --> ET
    OR -. implémente .-> IM
    OR -. implémente .-> MO
    MR -. implémente .-> FM
    ET -. implémente .-> MT
```

Passer du dictionnaire aux commandes de l'ERP dans MongoDB revient à changer `TRAINING_SOURCE_URL` : `core.py` choisit l'implémentation d'`OrderRepositoryInterface`, sans toucher à `TrainingService`, `MLTrainer` ni `MLPredict`. Une méthode ne s'ajoute à une interface que lorsqu'un utilisateur en a besoin (YAGNI).

---

## 12. `core.py`, racine de composition

`core.py` est le seul endroit qui connaît les classes concrètes. Il propose un assemblage par point d'entrée, à partir d'une configuration reçue en paramètre :

```text
build_prediction_service(settings)        API et commande predict
  ├─ FileModelRepository.load()
  └─ MLPredict(modèle, seuil, version), ou None si aucun modèle

build_training_service(settings)          commande train
  ├─ build_order_repository(settings)    selon TRAINING_SOURCE_URL
  │    ├─ memory://   InMemoryOrderRepository, rempli par save() avec le générateur
  │    └─ mongodb://  MongoOrderRepository (commandes de l'ERP)
  ├─ MLTrainer(pipeline, splitter, MlflowTracker)
  ├─ FileModelRepository
  └─ TrainingService
```

Le chargement au démarrage évite de relire le fichier à chaque requête. Il n'y a ni singleton ni état global : chaque point d'entrée crée sa configuration et ses objets, et les tests construisent les leurs. L'assemblage de l'entraînement importe MLflow à l'intérieur de la fonction : l'API ne le charge jamais (ADR-0014).

---

## 13. API FastAPI

`api/app.py` crée l'application et tente de charger le modèle une fois.

| Endpoint | Méthode | Fonction | Cas d'erreur |
|---|---:|---|---|
| `/health` | GET | processus vivant | normalement 200 |
| `/health/ready` | GET | modèle disponible | 503 si absent |
| `/predict` | POST | prédire une commande (en-tête `X-API-Key` obligatoire) | 401 sans clé valide, 422 si commande invalide, 503 si modèle absent |

Exemple de requête :

```json
{
  "hour": 14,
  "day_of_week": 2,
  "weekend": 0,
  "distance_km": 4.5,
  "order_value_eur": 80.0,
  "weight_kg": 2.0,
  "stock_available": 1,
  "preparation_time_min": 20.0,
  "carrier_capacity": 0.8,
  "weather": "normal",
  "delivery_zone": "centre",
  "customer_type": "premium"
}
```

Exemple de réponse :

```json
{
  "express_eligible": true,
  "decision": "oui",
  "probability": 0.8734,
  "model_version": "1.0.0",
  "prediction_timestamp": "2026-10-22T15:30:00+00:00"
}
```

### Liveness et readiness

`/health` indique que le processus HTTP vit. Il ne garantit pas que le service peut prédire. `/health/ready` retourne `503` tant que le modèle n'est pas chargé. Cette distinction est essentielle pour un orchestrateur comme Kubernetes.

---

## 14. CLI et scénarios

```bash
python -m src.app train
python -m src.app serve
python -m src.app predict --file order.json
```

### Entraînement

```text
CLI → Settings() → build_training_service(settings)
    → TrainingService.run() → get_training_data()
    → MLTrainer.train() → MlflowTracker.log_run()
    → FileModelRepository.save()
```

### Serveur

```text
CLI → uvicorn → create_app()
    → build_prediction_service(settings)
    → modèle chargé une fois
    → requêtes HTTP
```

### Prédiction locale

```text
CLI → lecture JSON → OrderEntity
    → build_prediction_service(settings) → MLPredict.predict()
    → JSON sur stdout
```

L'entraînement est une commande CLI plutôt qu'un endpoint public : il consomme des ressources et doit être déclenché par un job contrôlé.

---

## 15. Configuration

`config.py` utilise `pydantic-settings`. Les valeurs viennent des variables d'environnement ou de `.env`, avec des valeurs par défaut.

```dotenv
MODEL_PATH=notebooks/artifacts/express_delivery_model.joblib
MODEL_THRESHOLD=0.5
MODEL_VERSION=1.0.0
API_KEYS=<clés séparées par des virgules>
TRAINING_SOURCE_URL=memory://
CANARY_PERCENT=0
LOG_LEVEL=INFO
```

La configuration est lue une seule fois par point d'entrée (`cli.py`), puis passée aux classes qui en ont besoin : aucune classe métier ne lit `Settings` elle-même. Elle varie selon l'environnement sans modifier le code métier. Le fichier `.env` ne doit pas contenir de secret versionné ; `.env.example` documente le contrat.

---

## 16. Tests et qualité

Les tests de la version complète du dépôt montrent les niveaux de vérification utiles pour une architecture ML :

| Niveau | Vérification | Doublure possible |
|---|---|---|
| Unitaire | fonction ou classe isolée | faux modèle |
| Contrat | toutes les implémentations respectent une interface | repository mémoire |
| Cas d'usage | orchestration entre composants | prédicteur enregistreur |
| API | schémas, statuts et erreurs | client FastAPI |
| Intégration | fichiers, MLflow, datastore | artefact temporaire |

Ne testons pas toujours un vrai modèle pour tester une orchestration : un faux modèle vérifie rapidement les appels, les colonnes et les paramètres sans entraînement coûteux.

```bash
pytest
ruff check .
```

---

## 17. Clean Code, SOLID, KISS, YAGNI et DRY

### Clean Code

- noms explicites : `MLPredict`, `TrainTestSplitter`, `ModelRepositoryInterface` ;
- une classe par fichier ; les interfaces sont dans `domain/interface/` et portent le suffixe `Interface` ;
- fonctions orientées vers une action identifiable ;
- docstrings qui expliquent les décisions et les limites ;
- seuil et graine configurables ;
- erreurs non masquées silencieusement.


### SOLID

| Principe | Illustration |
|---|---|
| **S — Single Responsibility** | le splitter sépare ; le trainer entraîne ; le tracker journalise ; le service d'entraînement orchestre ; le predictor prédit ; le repository stocke ; `core.py` assemble |
| **O — Open/Closed** | ajouter un repository SQL ou changer de classifieur ne modifie ni le trainer ni le service d'entraînement : le type de modèle est lu dans le pipeline |
| **L — Liskov Substitution** | les implémentations respectent exactement leur interface : `TrainingService` n'appelle que des méthodes déclarées dans les interfaces |
| **I — Interface Segregation** | chaque interface ne déclare que ce que ses utilisateurs appellent |
| **D — Dependency Inversion** | les classes reçoivent leurs dépendances (interfaces, configuration) au lieu de les créer ; `domain` ne dépend de rien |

### KISS — Keep It Simple

Un dictionnaire mémoire et un fichier local suffisent pour démontrer la chaîne complète. Kafka, Kubernetes et une base distribuée seraient prématurés pour ce périmètre.

### YAGNI — You Ain't Gonna Need It

La version lite ne fournit pas encore historique complet des prédictions, base transactionnelle ou registre de modèles de production. On ajoute une capacité quand un besoin concret la justifie.

### DRY — Don't Repeat Yourself

Les colonnes sont définies une fois dans `order_feature.py`. La conversion commande → DataFrame est réutilisée. La fiche du modèle reprend `FEATURE_COLUMNS` au lieu de recopier la liste.

---

## 18. Limites et trajectoire de production

Ce qui est en place : source MongoDB, réentraînement orchestré par Airflow avec comparaison challenger contre champion, canary du modèle, clé d'API et validation stricte, observabilité tout-en-un avec Traceway, notifications temps réel, CI/CD vers GitHub Container Registry. Les limites restantes, chacune suivie dans un ADR :

1. le modèle servi est un fichier, sans Model Registry ; la version vient de la configuration (ADR-0002) ;
2. le déploiement sur la machine de prod reste manuel : la CD publie l'image sans la déployer (ADR-0003) ;
3. pas encore d'OAuth2, de HTTPS ni de limite de débit : ils arriveront avec le reverse proxy du VPS (ADR-0007) ;
4. les alertes et les SLO se configurent dans l'interface de Traceway, pas dans le dépôt ; la dérive des données (PSI) n'est visible que dans MLflow et dans les logs (ADR-0008, ADR-0011) ;
5. l'interface du logisticien n'a pas d'authentification et ne gère qu'une file pour tous les secteurs (ADR-0017) ;
6. l'API n'enregistre pas ses prédictions : pas d'audit ni de mesure de la qualité sur le trafic réel (ADR-0001).

```mermaid
flowchart LR
    A[Aujourd'hui<br/>une machine] --> B[VPS<br/>reverse proxy, HTTPS, OAuth2]
    B --> C[Déploiement automatique<br/>par la CD]
    C --> D[Alertes et SLO<br/>décrits dans le dépôt]
    D --> E[Model Registry<br/>historique des prédictions]
```

Chaque étape doit être motivée par un besoin, testée par un contrat et documentée par une décision d'architecture.

---

## 19. Questions de révision

1. Pourquoi `order_id` ne doit-il pas être envoyé au modèle ?
2. Que se passe-t-il si l'API démarre sans fichier `.joblib` ?
3. Pourquoi charger le modèle au démarrage ?
4. Quel risque de modifier `FEATURE_COLUMNS` dans un seul fichier ?
5. Quelle différence entre probabilité et décision ?
6. Pourquoi l'entraînement est-il une commande CLI ?
7. Que changer pour remplacer le dictionnaire par PostgreSQL ?
8. Pourquoi les classes reçoivent-elles leur configuration au lieu de la lire ?
9. Quels éléments relèvent de YAGNI plutôt que d'un oubli ?

---

## 20. Synthèse

```text
configuration
  → données synthétiques
  → OrderEntity
  → features pandas
  → prétraitement
  → régression logistique
  → métriques MLflow
  → artefact Joblib
  → chargement au démarrage
  → FastAPI /predict
  → PredictionEntity
```

La valeur pédagogique ne vient pas seulement du modèle. Elle vient de la chaîne complète : contrats de données, configuration, stockage, CLI, API et tests. C'est cette chaîne qui transforme une cellule de notebook en logiciel exploitable.



