# rag-no-kubernetes

The [air-passenger-rights-rag](https://github.com/gabrielbelcastro/air-passenger-rights-rag) agent
(LangGraph + pgvector, answers questions about Brazil's ANAC Resolution 400/2016) behind an HTTP
API, on Kubernetes: two API replicas, PostgreSQL with a volume, a Job that loads the regulation,
updates without downtime and rollback.

> 🇧🇷 [Resumo em português](#resumo-em-português) no fim da página.

[![ci](https://github.com/gabrielbelcastro/rag-no-kubernetes/actions/workflows/ci.yml/badge.svg)](https://github.com/gabrielbelcastro/rag-no-kubernetes/actions/workflows/ci.yml)

> **Tested on every push to `main` and every pull request** in a disposable
> [kind](https://kind.sigs.k8s.io) cluster with one node, inside GitHub Actions, with a fake language
> model. It is a test cluster, not production.

## Design

```mermaid
flowchart LR
    U([POST /ask]) --> S[Service rag-api]
    subgraph rag [namespace rag, restricted]
        S --> A1[API Pod]
        S --> A2[API Pod]
        A1 --> P[(postgres-0<br/>pgvector)]
        A2 --> P
        P --- V[[volume 1 Gi]]
        J[Job load-regulation<br/>74 chunks, once] --> P
        C[/ConfigMap/] -.-> A1 & A2
        X[/Secrets/] -.-> A1 & A2 & P & J
    end
```

The agent is a dependency pinned to a published commit; no code was copied from it. This repository
adds the API ([src/rag_api](src/rag_api)), the image and the manifests ([k8s](k8s)).

| decision | why |
|---|---|
| Kustomize, not Helm | one application with small differences between environments. Plain YAML, already inside `kubectl`, and the ConfigMap name carries a hash of its content, so a config change rolls the Pods. Helm would pay off to distribute the app to others |
| StatefulSet for PostgreSQL | stable name and its own volume: a new `postgres-0` finds the same data |
| liveness ignores the database, readiness checks it | restarting the API does not fix a database that is down; taking the Pod out of traffic is the right reaction |
| `maxUnavailable: 0`, `preStop: sleep 5` | a new Pod is ready before an old one leaves, and the old one keeps answering for 5 more seconds, time for the node to stop sending it connections |
| embedding model inside the image (MiniLM, Apache-2.0) | a new Pod starts without downloading anything. The original repository measured EmbeddingGemma as better (hit@5 0.97 against 0.77); it is five times bigger and has its own licence terms |
| fake language model by default | the tests need no key and cost nothing. In the cluster the vector search is real; the two model steps, grading the excerpts and writing the answer, are fake. `k8s/overlays/claude` is meant to switch to Claude, but CI only validates its manifests: it was never deployed |
| Secrets created by the script, never in git | random passwords on each cluster |
| the API has its own database role, read-only | a flaw in the API cannot erase the regulation or run commands on the database. Only the Job holds the owner's password, and a NetworkPolicy refuses every other Pod |

## The cluster test

[ci.yml](.github/workflows/ci.yml) creates the cluster in GitHub Actions and runs
[scripts/cluster.sh](scripts/cluster.sh), one step per claim:

| step | what has to happen |
|---|---|
| deploy, ask | the Job completes and the answer about hand luggage cites Art. 14 |
| database access | the API reads, and is refused DELETE, DROP, CREATE and COPY FROM PROGRAM; a Pod with another label cannot reach PostgreSQL |
| lose a replica | a Pod is deleted under traffic: zero failed questions |
| update to v2 | under traffic, until the last old Pod is gone: zero failed questions, v2 answering at the end |
| bad release | v3 runs and passes liveness, but looks for a schema that does not exist. Readiness holds it back, only v2 answers, `rollout undo` restores it: zero failed questions |
| lose the database Pod | it stays away for more than 45 seconds. Questions fail (single replica), the API Pods leave the traffic and are not restarted; when it returns, both Pods find the 74 chunks in the volume and questions are answered again |

"Under traffic" is [scripts/under_traffic.py](scripts/under_traffic.py): four clients asking
non-stop, a new connection each time, no retries. One failure fails the build. On 31 December 2026
([commit `ee438c5`](https://github.com/gabrielbelcastro/rag-no-kubernetes/actions/runs/53002453094)) the
three steps answered 665, 1,126 and 4,007 questions, with zero failures.

Running the image, and then the cluster, found what the static checks could not:

- The container that waits for PostgreSQL never connected: `pg_isready` ran as a uid with no name in
  that image. It now receives `PGUSER`.
- The load step could not read the regulation: `ADD --chmod` also applied to the folder it created.
- The cluster test itself was too kind. The database came back in about 1.5 s, before liveness could
  react, and any stalled rollout counted as a refused release. Both now have to fail for the right reason.
- The memory request was 512Mi and the API peaks at 748 MiB in the cluster, because the
  embedding model stays in memory. It is 768Mi now.

## Run it

```bash
uv sync
uv run pytest                          # API and manifests, no cluster
kubectl kustomize k8s/overlays/kind    # see what would be applied

# With Docker and kind on Linux:
kind create cluster --name rag --config ci/kind.yaml
scripts/cluster.sh build && scripts/cluster.sh deploy && scripts/cluster.sh ask
kind delete cluster --name rag
```

The Pod template of a Job cannot be changed. To apply a new image tag with `kubectl apply -k`, delete
the Job first (`kubectl -n rag delete job load-regulation`); the new one sees the full table and does
nothing. It compares only the number of chunks: a new text with the same count needs `--force`.

## Left out, on purpose

- **PostgreSQL high availability and backup.** One replica, one volume. In production this would be a
  managed database or an operator.
- **Losing a node.** The cluster has one, so spreading the replicas cannot be tested here. A
  PodDisruptionBudget is also left out.
- **Ingress, TLS, authentication, autoscaling, metrics.**
- **Secret encryption.** A Secret is only base64; production needs encryption at rest or an external vault.

## Credits

Written for this project, following the official [Kubernetes](https://kubernetes.io/docs/) and
[kind](https://kind.sigs.k8s.io/docs/user/configuration/) documentation. Uses kind and
[helm/kind-action](https://github.com/helm/kind-action) (Apache-2.0),
[pgvector](https://github.com/pgvector/pgvector) (PostgreSQL License),
[kubernetes-validate](https://pypi.org/project/kubernetes-validate/) (Apache) and the
[MiniLM](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2) model
(Apache-2.0). Code: MIT. Not legal advice.

---

## Resumo em português

Coloca no Kubernetes o agente de RAG sobre a Resolução ANAC nº 400/2016: API com duas réplicas,
PostgreSQL com pgvector e volume, Job de carga, ConfigMap, Secret, verificações de saúde, limites de
CPU e memória, atualização sem queda e volta de versão. O fluxo do GitHub Actions cria um cluster
`kind` descartável, apaga uma réplica, publica uma versão ruim e desfaz, com perguntas chegando o
tempo todo; uma pergunta sem resposta reprova. Roda a cada push na `main` e a cada
pull request, com modelo de linguagem falso. O `kind` é cluster de teste, não produção.
