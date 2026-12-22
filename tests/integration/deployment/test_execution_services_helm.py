"""Deployment contracts rendered with the actual Helm CLI."""
from functools import partial

import pytest
import yaml

from tests.integration.deployment.charts import assert_rejected, render as render_chart

pytestmark = pytest.mark.infrastructure
DIGEST = "example.test/service@sha256:" + "a" * 64
render = partial(render_chart, "execution-services")


def test_disabled_defaults_and_security_boundaries():
    docs = render()
    assert not {"Secret", "ClusterRole", "ClusterRoleBinding", "Service"} & {d['kind'] for d in docs}
    accounts = {d['metadata']['name']: d for d in docs if d['kind'] == 'ServiceAccount'}
    deployments = [d for d in docs if d["kind"] == "Deployment"]
    assert {d["metadata"]["name"] for d in deployments} == {"mic3-worker", "mic3-publisher"}
    for deployment in deployments:
        name = deployment['metadata']['name']
        worker = name == 'mic3-worker'
        assert deployment['spec']['replicas'] == 0
        assert deployment['spec']['strategy']['type'] == 'Recreate'
        pod = deployment['spec']['template']['spec']
        assert pod['serviceAccountName'] == name
        assert pod['automountServiceAccountToken'] == accounts[name]['automountServiceAccountToken'] == worker
        assert pod['securityContext'] == {'runAsNonRoot': True, 'seccompProfile': {'type':'RuntimeDefault'}}
        c = pod['containers'][0]
        assert c['securityContext'] == {'readOnlyRootFilesystem': True, 'allowPrivilegeEscalation': False, 'capabilities': {'drop':['ALL']}}
        assert not c.get('ports')
        assert c.get('args', []) == (['--execute'] if worker else [])
        for kind in ['requests','limits']:
            assert {'cpu','memory','ephemeral-storage'} <= c['resources'][kind].keys()
        env = {e['name']: e for e in c['env']}
        assert env['KAFKA_SECURITY_PROTOCOL']['value'] == 'SSL'
        assert env['DB_PASSWORD']['valueFrom']['secretKeyRef'] == {'name': name+'-postgres-credentials', 'key':'password'}
        assert env['DB_USER']['valueFrom']['secretKeyRef']['key'] == 'username'
        assert env['DB_NAME']['valueFrom']['secretKeyRef']['key'] == 'database'
        volumes = {v['name']: v for v in pod['volumes']}
        assert volumes['identity']['secret']['secretName'] == name.replace('mic3-', 'mic3-kafka-')+'-tls'
        assert volumes['trust']['configMap']['name'] == 'mic3-kafka-trust'
        assert 'emptyDir' in volumes['temporary']
        assert 'EXECUTION_KUBECONFIG' not in env and 'EXECUTION_CONTEXT' not in env
        if worker:
            assert env['EXECUTION_CAPACITY']['value'] == '1'
            assert env['ARTIFACT_ACCESS_KEY']['valueFrom']['secretKeyRef']['name'] == 'mic3-artifact-reader-credentials'
        else:
            assert not any(e.startswith('ARTIFACT_') for e in env)


def test_rbac_is_exactly_the_current_adapter_contract():
    docs = render()
    role = next(d for d in docs if d['kind'] == 'Role')
    assert {(tuple(r["apiGroups"]), tuple(r["resources"]), frozenset(r["verbs"])) for r in role["rules"]} == {
        (("batch",), ("jobs",), frozenset({"get", "create"})),
        (("",), ("pods",), frozenset({"list"})),
    }
    binding = next(d for d in docs if d['kind'] == 'RoleBinding')
    assert binding['subjects'] == [{'kind':'ServiceAccount','name':'mic3-worker','namespace':'sandbox'}]


@pytest.mark.parametrize("override,reason", [
    ("publisher.image=example:latest", "/publisher/image"),
    ("worker.image=example@sha256:123", "/worker/image"),
    ("worker.replicas=2", "/worker/replicas"),
    ("worker.capacity=2", "/worker/capacity"),
    ("publisher.replicas=1", "publisher.image is required"),
    ("worker.replicas=1", "networkPolicy.apiPeers"),
    ("podIdentity.runAsUser=0", "/podIdentity/runAsUser"),
    ("modelValues.model.command={bad}", "'command' not allowed"),
    ("worker.databaseSecret=mic3-publisher-postgres-credentials", "separate database Secrets"),
    ("kafka.securityProtocol=PLAINTEXT", "'securityProtocol' not allowed"),
    ("worker.tlsSecret=mic3-kafka-publisher-tls", "separate TLS identities"),
    ("artifactReaderSecret=mic3-artifact-uploader-credentials", "reader and uploader require separate"),
    ("kafka.eventsTopic=mic3.run.requests.v1", "topics must be distinct"),
])
def test_unsafe_or_incomplete_values_fail(override, reason):
    assert_rejected(render, override, reason)


def test_enabled_images_network_destinations_and_model_overrides(tmp_path):
    values = {'publisher':{'replicas':1,'image':DIGEST},'worker':{'replicas':1,'image':DIGEST},
              'networkPolicy':{'apiPeers':[{'ipBlock':{'cidr':'10.0.0.1/32'}}]},
              'modelValues':{'activeDeadlineSeconds':123,'storage':{'bucket':'test-artifacts'}}}
    path = tmp_path/'values.yaml'; path.write_text(yaml.safe_dump(values))
    docs = render('-f', str(path))
    deployments = {d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "Deployment"}
    assert set(deployments) == {"mic3-publisher", "mic3-worker"}
    for spec in deployments.values():
        assert spec["replicas"] == 1
        assert spec["template"]["spec"]["containers"][0]["image"] == DIGEST
    policies = {d['metadata']['name']:d['spec'] for d in docs if d['kind'] == 'NetworkPolicy'}
    peers = values["networkPolicy"]["apiPeers"]
    assert any(rule.get("to") == peers for rule in policies["mic3-worker"]["egress"])
    assert all(rule.get("to") != peers for rule in policies["mic3-publisher"]["egress"])
    cm = next(d for d in docs if d['kind'] == 'ConfigMap')
    operational = yaml.safe_load(cm['data']['values.yaml'])
    assert operational['activeDeadlineSeconds'] == 123
    assert set(operational['model']) == {'resources'}
    operational_path = tmp_path / 'model.yaml'
    operational_path.write_text(cm['data']['values.yaml'])
    invocation = {'runId':'12345678-1234-1234-1234-123456789abc','runFingerprint':'a'*64,
                  'model':{'id':'check','mode':'test','image':DIGEST,'command':['python','-c','pass'],
                           'workingDir':'/tmp','outputPath':'/outputs'}}
    catalog = tmp_path/'catalog.yaml'; catalog.write_text(yaml.safe_dump(invocation))
    job, = render_chart("model-run", "-f", str(operational_path), "-f", str(catalog))
    assert job['spec']['activeDeadlineSeconds'] == 123
    model = job['spec']['template']['spec']['initContainers'][0]
    assert model['image'] == DIGEST and model['command'] == invocation['model']['command']
