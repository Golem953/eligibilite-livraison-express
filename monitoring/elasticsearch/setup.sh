#!/bin/sh
# Préparation d'Elasticsearch et de Kibana pour les logs (ADR-0010). Idempotent : relancé à
# chaque démarrage, il réécrit les mêmes réglages.
#   - rétention : un index par jour, supprimé après 15 jours (RGPD.md) ;
#   - types : trace_id, service et level en mots-clés exacts, pour filtrer et relier à Jaeger ;
#   - Kibana : une vue de données « livraison-logs-* », prête dans Discover.
set -eu
ES=http://elasticsearch:9200
KIBANA=http://kibana:5601

until curl -sf "$ES/_cluster/health?wait_for_status=yellow&timeout=5s" >/dev/null; do sleep 3; done

curl -sf -X PUT "$ES/_ilm/policy/livraison-logs" -H 'Content-Type: application/json' -d '{
  "policy": {"phases": {
    "hot": {"actions": {}},
    "delete": {"min_age": "15d", "actions": {"delete": {}}}
  }}
}' >/dev/null

curl -sf -X PUT "$ES/_index_template/livraison-logs" -H 'Content-Type: application/json' -d '{
  "index_patterns": ["livraison-logs-*"],
  "template": {
    "settings": {"index.lifecycle.name": "livraison-logs", "number_of_replicas": 0},
    "mappings": {"properties": {
      "trace_id": {"type": "keyword"}, "span_id": {"type": "keyword"},
      "service": {"type": "keyword"}, "level": {"type": "keyword"},
      "logger": {"type": "keyword"}, "message": {"type": "text"}
    }}
  }
}' >/dev/null
echo "Elasticsearch : rétention de 15 jours et modèle d'index en place."

until curl -sf "$KIBANA/api/status" >/dev/null; do sleep 5; done
curl -s -X POST "$KIBANA/api/data_views/data_view" -H 'kbn-xsrf: true' -H 'Content-Type: application/json' -d '{
  "override": true,
  "data_view": {"id": "livraison-logs", "title": "livraison-logs-*", "name": "Logs livraison-express", "timeFieldName": "@timestamp"}
}' >/dev/null
echo "Kibana : vue de données « Logs livraison-express » créée."
