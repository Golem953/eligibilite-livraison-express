# Estimation budgétaire

Coût d'exploitation de `livraison-express-lite`, pour les trois hébergements étudiés dans l'[ADR-0004](ADR.md). Les prix sont des ordres de grandeur hors taxes relevés en 2025, à revalider au moment de commander : ils changent souvent.

## 1. Ce qu'il faut faire tourner

Mémoire estimée de chaque conteneur de `docker-compose.prod.yml`, en fonctionnement normal :

| Conteneur | Mémoire | Remarque |
|---|---|---|
| `api` | 0,3 Go | modèle scikit-learn chargé en mémoire ; × 2 pendant un canary (ADR-0005) |
| `mlflow` | 0,3 Go | interface seulement |
| `prometheus` | 0,2 Go | 15 jours de rétention (ADR-0008) |
| `rabbitmq`, `logisticien` | 0,3 Go | flux des commandes express (ADR-0015) |
| `elasticsearch`, `logstash`, `kibana` | ≈ 2 Go | logs (ADR-0010) ; tas Java limité à 512 Mo et 256 Mo |
| `jaeger` | 0,2 Go | traces en mémoire (ADR-0009) |
| Airflow : `airflow-apiserver`, `airflow-scheduler`, `airflow-dag-processor` | 2 à 2,5 Go | le plus gros poste |
| `airflow-postgres`, `docker-proxy` | 0,2 Go | |
| `train`, la nuit seulement | 0,5 à 1 Go | données d'entraînement chargées en mémoire |
| **Total** | **≈ 7 à 7,5 Go** | |

Le MongoDB des analystes n'est pas compté : il appartient aux analystes et tourne déjà (ADR-0006).

**Dimensionnement retenu : 4 vCPU, 16 Go de mémoire, 160 Go de disque.** Avec la stack ELK, 8 Go ne laissent plus de marge pour les pics (entraînement pendant un canary) ni pour le système. Le disque grossit avec les index de logs (15 jours de rétention).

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
| VPS 4 vCPU / 16 Go / 160 Go (Hetzner, OVHcloud, Scaleway : de 15 à 60 € selon l'hébergeur) | ≈ 20 € |
| Sauvegardes automatiques du VPS (≈ 20 % du prix du VPS) | ≈ 4 € |
| Copie des sauvegardes hors du VPS (stockage objet, quelques Go, ADR-0007) | ≈ 1 € |
| Nom de domaine (≈ 10 € par an) | ≈ 1 € |
| Certificat HTTPS (Let's Encrypt) | 0 € |
| GitHub (dépôt public) | 0 € |
| **Total** | **≈ 26 € par mois, ≈ 310 € par an** |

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

Le cloud managé réduit ce temps (pas de système à mettre à jour), mais pas assez pour compenser ≈ 410 € par mois sur un projet de cette taille.

## 4. Synthèse

| Hébergement | Coût par an | Pour quand |
|---|---|---|
| Local | 0 € | démonstrations, aujourd'hui |
| VPS européen | ≈ 310 € + 2 à 3 h par mois | dès que l'API doit être joignable depuis Internet |
| Cloud managé | ≈ 5 200 € | si la charge dépasse une machine ou si l'équipe ne peut pas exploiter de serveur |
