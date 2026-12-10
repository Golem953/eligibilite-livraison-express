# Estimation budgétaire

Coût d'exploitation de `livraison-express-lite`, pour les trois hébergements étudiés dans l'[ADR-0004](ADR.md). La décision et les autres sources de dépenses du cours (entraînement, stockage des logs, annotation, certification, sécurité) sont dans l'[ADR-0012](ADR.md). Les prix sont des ordres de grandeur hors taxes relevés en 2025, à revalider au moment de commander : ils changent souvent.

## 1. Ce qu'il faut faire tourner

Mémoire estimée de chaque conteneur de `docker-compose.prod.yml`, en fonctionnement normal :

| Conteneur | Mémoire | Remarque |
|---|---|---|
| `api` | 0,3 Go | modèle scikit-learn chargé en mémoire ; × 2 pendant un canary (ADR-0005) |
| `mlflow` | 0,3 Go | interface seulement |
| `rabbitmq`, `logisticien` | 0,3 Go | flux des commandes express (ADR-0017) |
| `traceway` | ≈ 1,5 Go | traces, logs et métriques (ADR-0008) ; mémoire de DuckDB plafonnée à 1 Go |
| Airflow : `airflow-apiserver`, `airflow-scheduler`, `airflow-dag-processor` | 2 à 2,5 Go | le plus gros poste |
| `airflow-postgres`, `docker-proxy` | 0,2 Go | |
| `train`, la nuit seulement | 0,5 à 1 Go | données d'entraînement chargées en mémoire |
| **Total** | **≈ 5,5 à 6 Go** | |

Le MongoDB des analystes n'est pas compté : il appartient aux analystes et tourne déjà (ADR-0006).

**Dimensionnement retenu : 4 vCPU, 8 Go de mémoire, 80 Go de disque.** La marge couvre les pics (entraînement pendant un canary) et le système. En regroupant traces, logs et métriques dans Traceway, l'observabilité tient dans environ 1,5 Go, contre environ 2,5 Go pour Prometheus, Jaeger et la stack ELK séparés (ADR-0008) : c'est ce qui évite de passer à 16 Go.

## 2. Coût mensuel par hébergement

### A. Local (aujourd'hui, ADR-0004)

| Poste | Coût |
|---|---|
| Machine | 0 € : poste existant |
| GitHub (dépôt public) : Actions, GitHub Container Registry | 0 € |
| **Total** | **0 €**, mais pas de disponibilité garantie ni d'accès depuis Internet |

### B. VPS européen (cible de l'ADR-0004)

| Poste | Coût mensuel |
|---|---|
| VPS 4 vCPU / 8 Go / 80 Go (Hetzner, OVHcloud, Scaleway : de 7 à 30 € selon l'hébergeur) | ≈ 10 € |
| Sauvegardes automatiques du VPS (≈ 20 % du prix du VPS) | ≈ 2 € |
| Copie des sauvegardes hors du VPS (stockage objet, quelques Go, ADR-0007) | ≈ 1 € |
| Nom de domaine (≈ 10 € par an) | ≈ 1 € |
| Certificat HTTPS (Let's Encrypt) | 0 € |
| GitHub (dépôt public) | 0 € |
| **Total** | **≈ 14 € par mois, ≈ 170 € par an** |

Si le dépôt devient privé : GitHub Free inclut 2 000 minutes d'Actions par mois et 500 Mo de stockage de paquets ; la CI actuelle (≈ 5 minutes par exécution) reste dans le gratuit jusqu'à environ 400 exécutions par mois.

### C. Cloud public avec services managés (écarté par l'ADR-0004)

Même architecture, avec la correspondance de l'ADR-0004 (exemple AWS) :

| Poste | Coût mensuel |
|---|---|
| Airflow managé (Amazon MWAA, plus petite taille) | ≈ 350 € |
| MongoDB managé (MongoDB Atlas M10), si les analystes ne fournissaient pas la base | ≈ 55 € |
| API en conteneur toujours actif (ECS Fargate, 0,5 vCPU / 1 Go) | ≈ 20 € |
| Stockage des artefacts (S3), secrets (Secrets Manager), supervision (CloudWatch) | ≈ 10 € |
| **Total** | **≈ 435 € par mois, ≈ 5 200 € par an** |

L'écart vient presque entièrement d'Airflow managé : c'est un argument de plus pour l'option VPS tant que la charge tient sur une machine.

## 3. Coût humain

Le VPS n'est pas « gratuit » en temps : mises à jour du système et des images, surveillance des alertes (ADR-0008), vérification des sauvegardes.

| Tâche | Temps estimé |
|---|---|
| Mises à jour de sécurité du VPS et des images Docker | 1 h par mois |
| Suivi des alertes et des réentraînements | 1 h par mois |
| Test de restauration des sauvegardes | 1 h par trimestre |
| **Total** | **≈ 2 à 3 h par mois** |

Le cloud managé réduit ce temps (pas de système à mettre à jour), mais pas assez pour compenser ≈ 420 € par mois sur un projet de cette taille.

## 4. Synthèse

| Hébergement | Coût par an | Pour quand |
|---|---|---|
| Local | 0 € | démonstrations, aujourd'hui |
| VPS européen | ≈ 170 € + 2 à 3 h par mois | dès que l'API doit être joignable depuis Internet |
| Cloud managé | ≈ 5 200 € | si la charge dépasse une machine ou si l'équipe ne peut pas exploiter de serveur |
