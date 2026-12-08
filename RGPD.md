# Données personnelles et normes (RGPD)

Comment `livraison-express-lite` respecte le Règlement général sur la protection des données (RGPD), et ce qui changerait avec des données réelles. Les mesures techniques sont détaillées dans l'[ADR-0007](ADR.md).

## 1. Le RGPD s'applique-t-il ?

**Oui, dès qu'on travaille avec les commandes réelles de l'ERP.** Les commandes ne contiennent ni nom, ni adresse, ni e-mail, mais chaque commande porte un `order_id` de l'ERP. L'entreprise peut relier cet identifiant à un client : ce sont donc des **données pseudonymisées**, que le RGPD considère comme des données personnelles (considérant 26).

En dev et en test, les commandes sont synthétiques (générateur, ETL simulé) : aucune personne réelle n'est concernée.

## 2. Registre du traitement

| Rubrique | Contenu |
|---|---|
| Finalité | Décider si une commande peut être livrée en express, et prévenir le logisticien des commandes éligibles |
| Base légale | Exécution du contrat de vente et de livraison (article 6.1.b), et intérêt légitime à organiser la logistique (article 6.1.f) |
| Personnes concernées | Clients qui passent commande |
| Données | Variables de la commande (heure, jour, distance, montant, poids, stock, temps de préparation, capacité du transporteur, météo, zone, type de client) et son identifiant `order_id` |
| Données exclues | Nom, adresse précise, coordonnées, moyen de paiement : le modèle n'en a pas besoin, l'application ne les reçoit jamais |
| Destinataires | L'équipe projet ; le logisticien, par RabbitMQ (identifiant, zone, distance, poids et probabilité des commandes express) |
| Sous-traitants | Hébergeur du VPS, dans l'Union européenne (ADR-0004). GitHub n'héberge que le code et les images, jamais de données |
| Transferts hors UE | Aucun |

## 3. Les principes, appliqués

| Principe (article 5) | Mise en œuvre |
|---|---|
| **Minimisation** | Seules les 12 variables du modèle et l'`order_id` sont traitées. Les catégories (`delivery_zone`, `customer_type`) sont volontairement grossières : pas d'adresse ni de code postal |
| **Limitation de la conservation** | L'API n'enregistre ni les commandes ni les prédictions (ADR-0001). Les logs des conteneurs de l'application (API, entraînement, MLflow, Prometheus) tournent : 5 fichiers de 10 Mo au plus par conteneur (`docker-compose.prod.yml`). Prometheus garde 15 jours de compteurs, sans donnée de commande (ADR-0008). Elasticsearch supprime chaque index de logs après 15 jours (ADR-0010). Jaeger garde les traces en mémoire, jusqu'à son redémarrage ; elles ne portent que l'`order_id`, la version du modèle et la décision (ADR-0009). Une commande express reste dans RabbitMQ jusqu'à ce que le logisticien l'ait préparée, puis en disparaît (ADR-0015). Les données d'entraînement restent dans le MongoDB des analystes, sous leur propre durée de conservation |
| **Exactitude** | Validation stricte des commandes reçues (ADR-0007) et des documents lus dans MongoDB (ADR-0013) : une donnée invalide est refusée, jamais corrigée en silence |
| **Intégrité et confidentialité** (article 32) | Clé d'API sur `/predict` et sur le flux temps réel, comptes MongoDB en lecture seule, ports limités à la machine, conteneurs non root et en lecture seule, secrets hors du dépôt (ADR-0007) |
| **Protection dès la conception** (article 25) | Les modèles MLflow ne contiennent que le pipeline et ses métriques, aucune commande. Les messages d'erreur de l'API ne recopient jamais les valeurs reçues |

## 4. Décision automatisée (article 22)

Le modèle décide seul de l'éligibilité à l'express. Cette décision **ne produit pas d'effet juridique** et n'affecte pas le client « de manière significative » : sans express, la commande est livrée normalement. L'article 22 ne s'applique donc pas. L'entreprise doit tout de même pouvoir expliquer la décision à un client qui le demande : le modèle est une régression logistique, dont les coefficients sont lisibles (ARCHITECTURE, section 8).

## 5. Droits des personnes

L'application ne stocke aucune commande : les demandes d'accès, de rectification ou d'effacement portent sur l'ERP et sur le MongoDB des analystes, et sont traitées par leurs responsables. Une commande effacée du MongoDB des analystes disparaît du prochain entraînement. Elle peut encore influencer le modèle en service jusqu'à ce réentraînement, au plus une nuit plus tard (ADR-0014).

## 6. Analyse d'impact (AIPD)

**Non requise** : pas de données sensibles, pas de surveillance systématique, pas de décision à effet juridique, et un volume modeste. À réexaminer si le modèle utilisait un jour des données de localisation précise ou un historique client.

## 7. Autres normes

- **Règlement européen sur l'IA (AI Act)** : un système qui priorise des livraisons ne figure pas parmi les usages à haut risque (annexe III). Il reste soumis à l'obligation générale de transparence envers les personnes concernées.
- **Sécurité** : les mesures de l'ADR-0007 suivent les recommandations de l'ANSSI pour les conteneurs (moindre privilège, système de fichiers en lecture seule, images figées).

## 8. Ce qui reste à faire avec des données réelles

- Inscrire le traitement au registre de l'entreprise, avec son délégué à la protection des données (DPO).
- Signer un contrat de sous-traitance (article 28) avec l'hébergeur du VPS.
- Fixer avec les analystes la durée de conservation des commandes dans MongoDB.
- Informer les clients du traitement dans la politique de confidentialité du site de vente.
