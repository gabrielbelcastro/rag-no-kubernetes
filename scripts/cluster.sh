#!/usr/bin/env bash
# The cluster test, one function per claim in the README. ci.yml runs them in this order.
#   scripts/cluster.sh <build|deploy|ask|lose-a-replica|update|bad-release|lose-the-database>
# It only ever talks to the kind cluster below, never to the current kubectl context.
set -euo pipefail
cd "$(dirname "$0")/.."

CLUSTER=${CLUSTER:-rag}
k() { kubectl --context "kind-$CLUSTER" -n rag "$@"; }
export -f k; export CLUSTER
under_traffic() { python3 scripts/under_traffic.py -- "$@"; }
image_in_use() { k get deployment rag-api -o jsonpath='{.spec.template.spec.containers[0].image}'; }

build() {
  # Plain single-platform images: the attestation manifests buildx adds by default can make
  # "kind load" fail when Docker uses the containerd image store.
  export BUILDX_NO_DEFAULT_ATTESTATIONS=1
  docker build --build-arg APP_VERSION=v1 -t rag-api:v1 .
  docker build --build-arg APP_VERSION=v2 -t rag-api:v2 .
  docker build -f ci/Dockerfile.bad -t rag-api:v3-bad ci
  kind load docker-image --name "$CLUSTER" rag-api:v1 rag-api:v2 rag-api:v3-bad
}

deploy() {
  k apply -f k8s/base/namespace.yaml
  # The password is born here, goes in through stdin and is never printed or written to a file.
  if ! k get secret postgres >/dev/null 2>&1; then
    printf 'POSTGRES_USER=rag\nPOSTGRES_DB=rag\nPOSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" |
      k create secret generic postgres --from-env-file=/dev/stdin
  fi
  k apply -k k8s/overlays/kind --dry-run=server
  k apply -k k8s/overlays/kind
  k rollout status statefulset/postgres --timeout=180s
  k wait --for=condition=complete job/load-regulation --timeout=300s
  k logs job/load-regulation -c load
  k rollout status deployment/rag-api --timeout=180s
  k get pods,svc,pvc -o wide
}

ask() {
  local answer
  answer=$(curl -fsS -X POST http://127.0.0.1:8080/ask -H 'Content-Type: application/json' \
    -d '{"question": "Quantos quilos posso levar na bagagem de mão?"}')
  echo "$answer"
  python3 -c 'import json,sys; assert "Art. 14" in json.loads(sys.argv[1])["citations"]' "$answer"
}

lose-a-replica() {
  local pod
  pod=$(k get pods -l app=rag-api -o jsonpath='{.items[0].metadata.name}')
  echo "deleting $pod"
  under_traffic bash -c "k delete pod $pod && k rollout status deployment/rag-api --timeout=120s"
}

update() {
  under_traffic bash -c "k set image deployment/rag-api api=rag-api:v2 &&
    k rollout status deployment/rag-api --timeout=180s"
  ask | grep '"version":"v2"'
}

bad-release() {
  # The rollout must get stuck, with v2 still answering, and the undo must bring v2 back.
  under_traffic bash -c '
    k set image deployment/rag-api api=rag-api:v3-bad
    if k rollout status deployment/rag-api --timeout=60s; then
      echo "the bad release was accepted"; exit 1
    fi
    k get pods -l app=rag-api
    k rollout undo deployment/rag-api
    k rollout status deployment/rag-api --timeout=120s'
  [ "$(image_in_use)" = rag-api:v2 ]
  k rollout history deployment/rag-api
  ask | grep '"version":"v2"'
}

lose-the-database() {
  # One replica: questions fail while it is away. What this proves is that the data stays in the
  # volume and that the API comes back without being restarted.
  local before after
  # A Pod of the previous release may still be shutting down: wait, or it would count as "before".
  timeout 60 bash -c 'until [ "$(k get pods -l app=rag-api -o name | wc -l)" -eq 2 ]; do sleep 1; done'
  before=$(k get pods -l app=rag-api -o jsonpath='{.items[*].metadata.name} {.items[*].status.containerStatuses[0].restartCount}')
  k delete pod postgres-0
  k rollout status statefulset/postgres --timeout=120s
  k wait --for=condition=ready pod -l app=rag-api --timeout=60s
  ask
  after=$(k get pods -l app=rag-api -o jsonpath='{.items[*].metadata.name} {.items[*].status.containerStatuses[0].restartCount}')
  echo "before: $before"; echo "after:  $after"
  [ "$before" = "$after" ]
}

"$@"
