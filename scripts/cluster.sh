#!/usr/bin/env bash
# The cluster test, one function per claim in the README. ci.yml runs them in this order.
#   scripts/cluster.sh <build|deploy|ask|database-access|lose-a-replica|update|bad-release|lose-the-database|memory>
# It only ever talks to the kind cluster below, never to the current kubectl context.
set -euo pipefail
cd "$(dirname "$0")/.."

CLUSTER=${CLUSTER:-rag}
k() { kubectl --context "kind-$CLUSTER" -n rag "$@"; }
export -f k; export CLUSTER
# "rollout status" returns while the last old Pod is still shutting down: wait until it is gone.
only_two_pods() {
  timeout 60 bash -c 'until [ "$(k get pods -l app=rag-api -o name | wc -l)" -eq 2 ]; do sleep 1; done'
}
api_pods_and_restarts() {
  k get pods -l app=rag-api -o jsonpath='{.items[*].metadata.name} {.items[*].status.containerStatuses[0].restartCount}'
}
status_inside() { # HTTP status of a path, asked from inside one Pod
  k exec "$1" -- python -c 'import http.client, sys
c = http.client.HTTPConnection("127.0.0.1", 8000, timeout=10)
c.request("GET", sys.argv[1]); print(c.getresponse().status)' "$2"
}
under_traffic() { python3 scripts/under_traffic.py "$@"; }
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
  # The passwords are born here, go in through stdin and are never printed or written to a file.
  if ! k get secret postgres >/dev/null 2>&1; then
    printf 'POSTGRES_USER=rag\nPOSTGRES_DB=rag\nPOSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" |
      k create secret generic postgres --from-env-file=/dev/stdin
  fi
  if ! k get secret postgres-reader >/dev/null 2>&1; then
    printf 'READER_PASSWORD=%s\n' "$(openssl rand -hex 24)" |
      k create secret generic postgres-reader --from-env-file=/dev/stdin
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
  answer=$(curl -fsS -m 15 -X POST http://127.0.0.1:8080/ask -H 'Content-Type: application/json' \
    -d '{"question": "Quantos quilos posso levar na bagagem de mão?"}')
  echo "$answer"
  python3 -c 'import json,sys; assert "Art. 14" in json.loads(sys.argv[1])["citations"]' "$answer"
}

database-access() {
  # The role: the API reads and is refused everything else.
  k exec deployment/rag-api -- python -c '
import os, psycopg
conn = psycopg.connect(os.environ["DATABASE_URL"].replace("+psycopg", ""), autocommit=True)
print("rows it can read:", conn.execute("SELECT count(*) FROM res400_minilm").fetchone()[0])
for sql in ("DELETE FROM res400_minilm", "DROP TABLE res400_minilm", "CREATE TABLE mine (i int)",
            "COPY res400_minilm FROM PROGRAM $$id$$"):
    try:
        conn.execute(sql)
    except psycopg.errors.InsufficientPrivilege:
        print("refused:", sql)
    else:
        raise SystemExit("accepted: " + sql)'
  # The network: the same Pod gets in with the label of the Job and is refused with another one.
  # The first half matters: without it, a broken Pod would look like a refusal.
  [ "$(knock load-regulation)" = 0 ]
  [ "$(knock stranger)" = 2 ]
  echo "network: load-regulation reached PostgreSQL, stranger did not"
}
knock() { # what pg_isready returns in a new Pod with this app label: 0 answered, 2 no answer
  local image
  image=$(k get statefulset postgres -o jsonpath='{.spec.template.spec.containers[0].image}')
  k apply -f - >&2 <<YAML
apiVersion: v1
kind: Pod
metadata: {name: knock-$1, labels: {app: $1}}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext: {runAsNonRoot: true, runAsUser: 999, seccompProfile: {type: RuntimeDefault}}
  containers:
    - name: knock
      image: $image
      command: [sh, -c, 'for i in 1 2 3 4 5; do pg_isready -q -h postgres -t 3; code=\$?; [ \$code = 0 ] && break; sleep 1; done; echo \$code']
      resources: {requests: {cpu: 10m, memory: 16Mi}, limits: {cpu: 100m, memory: 32Mi}}
      securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: [ALL]}}
YAML
  k wait --for=jsonpath='{.status.phase}'=Succeeded "pod/knock-$1" --timeout=60s >&2
  k logs "knock-$1"
  k delete pod "knock-$1" >&2
}

lose-a-replica() {
  local pod
  pod=$(k get pods -l app=rag-api -o jsonpath='{.items[0].metadata.name}')
  echo "deleting $pod"
  under_traffic -- bash -c "k delete pod $pod && k rollout status deployment/rag-api --timeout=120s"
}

update() {
  under_traffic -- scripts/cluster.sh _update
  ask | grep '"version":"v2"'
}
_update() {
  k set image deployment/rag-api api=rag-api:v2
  k rollout status deployment/rag-api --timeout=180s
  only_two_pods
}

bad-release() {
  # The rollout must get stuck, with v2 still answering, and the undo must bring v2 back.
  under_traffic --only-version v2 -- scripts/cluster.sh _bad-release
  [ "$(image_in_use)" = rag-api:v2 ]
  k rollout history deployment/rag-api
  ask | grep '"version":"v2"'
}
_bad-release() {
  local bad state
  k set image deployment/rag-api api=rag-api:v3-bad
  if k rollout status deployment/rag-api --timeout=60s; then
    echo "the bad release was accepted"; return 1
  fi
  k get pods -l app=rag-api
  # Stuck for the right reason: v3 is running and alive, and it is readiness that holds it back.
  # A Pod that could not be scheduled, pulled or started would also stall, and must not pass.
  bad=$(k get pods -l app=rag-api -o jsonpath='{.items[?(@.spec.containers[0].image=="rag-api:v3-bad")].metadata.name}')
  state=$(k get pod "$bad" -o jsonpath='{.status.containerStatuses[0].started} {.status.containerStatuses[0].ready} {.status.containerStatuses[0].restartCount}')
  echo "$bad: started, ready, restarts: $state"
  [ "$state" = "true false 0" ]
  [ "$(status_inside "$bad" /healthz) $(status_inside "$bad" /readyz)" = "200 503" ]
  k rollout undo deployment/rag-api
  k rollout status deployment/rag-api --timeout=120s
  only_two_pods
}

lose-the-database() {
  # One replica: questions fail while it is away. It stays away longer than the 30 s that liveness
  # tolerates, so an API that depended on the database to stay alive would be restarted here.
  local before after pod
  only_two_pods
  before=$(api_pods_and_restarts)
  k scale statefulset/postgres --replicas=0
  k wait --for=delete pod/postgres-0 --timeout=60s
  k wait --for=condition=ready=false pod -l app=rag-api --timeout=60s
  if ask; then echo "answered without a database"; return 1; fi
  sleep 45
  k scale statefulset/postgres --replicas=1
  k rollout status statefulset/postgres --timeout=120s
  k wait --for=condition=ready pod -l app=rag-api --timeout=60s
  ask
  for pod in $(k get pods -l app=rag-api -o jsonpath='{.items[*].metadata.name}'); do
    [ "$(status_inside "$pod" /readyz)" = 200 ] # all the chunks are still in the volume
  done
  after=$(api_pods_and_restarts)
  echo "before: $before"; echo "after:  $after"
  [ "$before" = "$after" ]
}

memory() {
  # Highest use since each container started, read from its own cgroup: no metrics-server needed.
  # It includes the file cache the kernel can take back.
  local pod
  for pod in $(k get pods --field-selector=status.phase=Running -o name); do
    echo "$pod: peak $(($(k exec "$pod" -- cat /sys/fs/cgroup/memory.peak) / 1048576)) MiB"
  done
}

"$@"
