"""Checks the rendered manifests without a cluster.

First against the official Kubernetes schemas (strict: an unknown field is an error), then the
links between objects, which a schema cannot see. A cluster is still the real test: ci.yml.
"""

import copy
import shutil
import subprocess
from pathlib import Path

import kubernetes_validate
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
KUBERNETES = "1.37"  # same minor version as ci/kind.yaml
OVERLAYS = ["base", "overlays/kind", "overlays/claude"]

pytestmark = pytest.mark.skipif(not shutil.which("kubectl"), reason="kubectl not installed")


@pytest.fixture(scope="module", params=OVERLAYS)
def objects(request):
    out = subprocess.run(
        ["kubectl", "kustomize", str(ROOT / "k8s" / request.param)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )  # fmt: skip
    return list(yaml.safe_load_all(out.stdout))


def find(objects, kind, name):
    return next(o for o in objects if (o["kind"], o["metadata"]["name"]) == (kind, name))


def pod_specs(objects):
    return {
        f"{o['kind']}/{o['metadata']['name']}": o["spec"]["template"]["spec"]
        for o in objects
        if o["kind"] in ("Deployment", "StatefulSet", "Job")
    }


def containers(objects):
    for owner, spec in pod_specs(objects).items():
        for c in spec.get("initContainers", []) + spec["containers"]:
            yield f"{owner}/{c['name']}", c


def test_schema(objects):
    for o in objects:
        kubernetes_validate.validate(o, KUBERNETES, strict=True)


def test_schema_check_catches_a_typo(objects):
    broken = copy.deepcopy(find(objects, "Deployment", "rag-api"))
    broken["spec"]["replica"] = 2
    with pytest.raises(kubernetes_validate.ValidationError, match="'replica' was unexpected"):
        kubernetes_validate.validate(broken, KUBERNETES, strict=True)


def test_everything_lives_in_the_rag_namespace(objects):
    assert {o["metadata"].get("namespace") for o in objects if o["kind"] != "Namespace"} == {"rag"}


def test_services_reach_a_named_port_of_the_pods_they_select(objects):
    workloads = [o for o in objects if o["kind"] in ("Deployment", "StatefulSet")]
    for service in (o for o in objects if o["kind"] == "Service"):
        selector = service["spec"]["selector"].items()
        pods = [w["spec"]["template"] for w in workloads
                if selector <= w["spec"]["template"]["metadata"]["labels"].items()]  # fmt: skip
        assert len(pods) == 1, service["metadata"]["name"]
        ports = {p["name"]: p["containerPort"] for c in pods[0]["spec"]["containers"] for p in c["ports"]}
        for port in service["spec"]["ports"]:
            target = port.get("targetPort", port["port"])
            assert target in ports or target in ports.values()


def test_config_and_secret_references_exist(objects):
    configmaps = {o["metadata"]["name"] for o in objects if o["kind"] == "ConfigMap"}
    for name, c in containers(objects):
        for source in c.get("envFrom", []):
            if "configMapRef" in source:
                assert source["configMapRef"]["name"] in configmaps, name
            else:
                assert source["secretRef"]["name"] in {"postgres", "anthropic"}, name
    for owner, pod in pod_specs(objects).items():
        for volume in pod.get("volumes", []):
            assert volume.get("configMap", {}).get("name") in configmaps | {None}, owner


def test_the_api_never_receives_the_password_of_the_database_owner(objects):
    api = pod_specs(objects)["Deployment/rag-api"]["containers"][0]
    secrets = {s["secretRef"]["name"] for s in api["envFrom"] if "secretRef" in s}
    secrets |= {e["valueFrom"]["secretKeyRef"]["name"] for e in api["env"] if "valueFrom" in e}
    assert "postgres-reader" in secrets and "postgres" not in secrets


def test_only_the_api_and_the_job_reach_the_database(objects):
    policy = find(objects, "NetworkPolicy", "postgres")["spec"]
    labels = {o["spec"]["template"]["metadata"]["labels"]["app"] for o in objects
              if o["kind"] in ("Deployment", "Job")}  # fmt: skip
    [rule] = policy["ingress"]
    [source] = rule["from"]
    [expression] = source["podSelector"]["matchExpressions"]
    assert policy["podSelector"]["matchLabels"] == {"app": "postgres"}
    assert set(expression["values"]) == labels == {"rag-api", "load-regulation"}


def test_no_secret_is_versioned(objects):
    assert not [o for o in objects if o["kind"] == "Secret"]


def test_every_container_has_requests_and_limits(objects):
    for name, c in containers(objects):
        for kind in ("requests", "limits"):
            assert {"cpu", "memory"} <= c["resources"][kind].keys(), name


def test_images_are_pinned(objects):
    for name, c in containers(objects):
        assert "@sha256:" in c["image"] or c["image"] == "rag-api:v1", name


def test_pods_meet_the_restricted_standard_the_namespace_enforces(objects):
    for name, spec in pod_specs(objects).items():
        assert spec["securityContext"]["runAsNonRoot"] is True, name
        assert spec["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault", name
    for name, c in containers(objects):
        assert c["securityContext"]["allowPrivilegeEscalation"] is False, name
        assert c["securityContext"]["capabilities"]["drop"] == ["ALL"], name


def test_update_never_goes_below_the_desired_replicas(objects):
    spec = find(objects, "Deployment", "rag-api")["spec"]
    assert spec["replicas"] == 2
    assert spec["strategy"]["rollingUpdate"] == {"maxUnavailable": 0, "maxSurge": 1}
    pod = spec["template"]["spec"]
    api = pod["containers"][0]
    assert api["lifecycle"]["preStop"]["sleep"]["seconds"] < pod["terminationGracePeriodSeconds"]
    # Liveness must not depend on the database; readiness must.
    assert api["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert api["readinessProbe"]["httpGet"]["path"] == "/readyz"


def test_waiting_for_postgres_names_the_user(objects):
    # The API's uid has no name in the postgres image, and pg_isready never connects without one.
    init = find(objects, "Job", "load-regulation")["spec"]["template"]["spec"]["initContainers"][0]
    assert "PGUSER" in {e["name"] for e in init.get("env", [])}
