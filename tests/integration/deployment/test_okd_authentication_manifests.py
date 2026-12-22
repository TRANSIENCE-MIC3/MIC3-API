"""Contract tests for the EOSC/OKD authentication deployment manifests."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.integration.deployment.oidc import assert_oidc_client

pytestmark = pytest.mark.infrastructure

ROOT = Path(__file__).resolve().parents[3]
OKD = ROOT / "deploy" / "okd"
KEYCLOAK = OKD / "keycloak"
DIGEST_IMAGE = re.compile(r"^[^\s]+@sha256:[0-9a-f]{64}$")


def load_yaml_documents(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as manifest:
        resources = []
        for document in yaml.safe_load_all(manifest):
            if document:
                resources.extend(
                    document["objects"] if document["kind"] == "Template" else [document]
                )
        return resources


def find_resource(
    documents: list[dict[str, Any]], kind: str, name: str
) -> dict[str, Any]:
    return next(
        document
        for document in documents
        if document["kind"] == kind and document["metadata"]["name"] == name
    )


def container(resource: dict[str, Any]) -> dict[str, Any]:
    return resource["spec"]["template"]["spec"]["containers"][0]


def environment_by_name(resource: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["name"]: entry for entry in container(resource).get("env", [])}


def test_eosc_realm_requires_verified_registration_without_seeded_authority() -> None:
    with (KEYCLOAK / "mic3-realm.json").open(encoding="utf-8") as realm_file:
        realm = json.load(realm_file)

    assert realm["realm"] == "mic3"
    assert realm["registrationAllowed"] is True
    assert realm["resetPasswordAllowed"] is True
    assert realm["verifyEmail"] is True
    assert realm["duplicateEmailsAllowed"] is False
    assert realm["editUsernameAllowed"] is False
    assert "length(15)" in realm["passwordPolicy"]
    assert realm["bruteForceProtected"] is True
    assert realm["permanentLockout"] is False
    assert realm["failureFactor"] == 5
    assert realm["maxDeltaTimeSeconds"] > realm["maxFailureWaitSeconds"]
    assert realm["attributes"][
        "actionTokenGeneratedByUserLifespan.verify-email"
    ] == "1800"
    assert realm["attributes"][
        "actionTokenGeneratedByUserLifespan.reset-credentials"
    ] == "900"
    assert {"users", "roles", "groups"}.isdisjoint(realm)


def test_eosc_smtp_uses_secret_substitution_and_starttls() -> None:
    realm = json.loads((KEYCLOAK / "mic3-realm.json").read_text())
    smtp = realm["smtpServer"]
    for field, variable in {
        "host": "HOST", "port": "PORT", "from": "FROM",
        "fromDisplayName": "FROM_NAME", "user": "USER", "password": "PASSWORD",
    }.items():
        assert smtp[field] == f"$(env:MIC3_SMTP_{variable})"
    assert smtp["auth"] == "true"
    assert smtp["starttls"] == "true"
    assert smtp["ssl"] == "false"
    job = load_yaml_documents(KEYCLOAK / "configure.yaml")[0]
    assert container(job)["envFrom"] == [
        {"secretRef": {"name": "mic3-keycloak-smtp"}}
    ]


def test_eosc_realm_clients_have_the_required_oidc_contract() -> None:
    with (KEYCLOAK / "mic3-realm.json").open(encoding="utf-8") as realm_file:
        realm = json.load(realm_file)
    clients = {client["clientId"]: client for client in realm["clients"]}

    assert set(clients) == {"mic3-api", "mic3-postman"}
    assert clients["mic3-api"]["bearerOnly"] is True

    postman = clients["mic3-postman"]
    assert_oidc_client(postman)
    assert postman["redirectUris"] == ["https://oauth.pstmn.io/v1/browser-callback"]


def test_keycloak_prerequisites_are_internal_and_isolated() -> None:
    prerequisites = load_yaml_documents(KEYCLOAK / "prerequisites.yaml")
    pvc = find_resource(
        prerequisites, "PersistentVolumeClaim", "mic3-keycloak-postgres-data"
    )
    postgres_service = find_resource(
        prerequisites, "Service", "mic3-keycloak-postgres"
    )
    keycloak_service = find_resource(prerequisites, "Service", "mic3-keycloak")
    route = find_resource(prerequisites, "Route", "mic3-keycloak")
    postgres = find_resource(
        prerequisites, "StatefulSet", "mic3-keycloak-postgres"
    )

    assert pvc["spec"]["accessModes"] == ["ReadWriteOncePod"]
    assert postgres_service["spec"]["type"] == "ClusterIP"
    assert keycloak_service["spec"]["type"] == "ClusterIP"
    assert [port["port"] for port in keycloak_service["spec"]["ports"]] == [8080]
    assert route["spec"]["tls"] == {
        "termination": "edge",
        "insecureEdgeTerminationPolicy": "Redirect",
    }
    assert "host" not in route["spec"]
    assert DIGEST_IMAGE.fullmatch(container(postgres)["image"])

    postgres_env = environment_by_name(postgres)
    credential_secrets = {
        entry["valueFrom"]["secretKeyRef"]["name"]
        for entry in postgres_env.values()
        if "valueFrom" in entry
    }
    assert credential_secrets == {"mic3-keycloak-postgres-credentials"}
    assert "mic3-postgres" not in postgres_service["metadata"]["name"]


def test_keycloak_uses_production_settings_and_restricted_runtime() -> None:
    deployment = find_resource(
        load_yaml_documents(KEYCLOAK / "application.yaml"),
        "Deployment",
        "mic3-keycloak",
    )
    pod = deployment["spec"]["template"]["spec"]
    keycloak = container(deployment)
    env = environment_by_name(deployment)

    assert deployment["spec"]["replicas"] == 1
    assert deployment["spec"]["strategy"]["type"] == "Recreate"
    assert keycloak["args"] == ["start"]
    assert DIGEST_IMAGE.fullmatch(keycloak["image"])
    for section in ("requests", "limits"):
        assert {"cpu", "memory"} <= keycloak["resources"][section].keys()
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert keycloak["securityContext"]["allowPrivilegeEscalation"] is False
    assert keycloak["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert env["KC_HTTP_ENABLED"]["value"] == "true"
    assert env["KC_PROXY_HEADERS"]["value"] == "xforwarded"
    assert env["KC_HOSTNAME_BACKCHANNEL_DYNAMIC"]["value"] == "true"
    assert env["KC_HOSTNAME"]["valueFrom"]["configMapKeyRef"]["name"] == (
        "mic3-keycloak-runtime"
    )
    assert env["KCRAW_DB_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"] == (
        "mic3-keycloak-postgres-credentials"
    )
    assert env["KC_BOOTSTRAP_ADMIN_PASSWORD"]["valueFrom"]["secretKeyRef"][
        "name"
    ] == "mic3-keycloak-bootstrap-admin"
    assert {probe["httpGet"]["port"] for probe in (
        keycloak["startupProbe"],
        keycloak["readinessProbe"],
        keycloak["livenessProbe"],
    )} == {"management"}
    assert "volumes" not in pod
    assert "volumeMounts" not in keycloak


def test_keycloak_config_map_has_a_stable_name() -> None:
    kustomization = yaml.safe_load(
        (KEYCLOAK / "kustomization.yaml").read_text(encoding="utf-8")
    )

    assert kustomization["configMapGenerator"] == [
        {"name": "mic3-keycloak-realm", "files": ["mic3-realm.json"]}
    ]
    assert kustomization["generatorOptions"]["disableNameSuffixHash"] is True
    assert kustomization["resources"] == [
        "prerequisites.yaml",
        "application.yaml",
    ]


def test_keycloak_configuration_job_is_explicit_and_restricted() -> None:
    job = load_yaml_documents(KEYCLOAK / "configure.yaml")[0]
    config = container(job)
    pod = job["spec"]["template"]["spec"]
    env = environment_by_name(job)

    assert job["kind"] == "Job"
    assert "name" not in job["metadata"]
    assert job["metadata"]["generateName"] == "mic3-keycloak-configure-"
    assert job["spec"]["ttlSecondsAfterFinished"] > 0
    assert job["spec"]["activeDeadlineSeconds"] > 0
    local_tool = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["keycloak-config"]
    assert DIGEST_IMAGE.fullmatch(config["image"]) and config["image"] == local_tool["image"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert config["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert env["KEYCLOAK_URL"]["value"] == "http://mic3-keycloak:8080"
    assert "KEYCLOAK_USER" not in env
    assert "KEYCLOAK_PASSWORD" not in env
    assert env["KEYCLOAK_GRANTTYPE"]["value"] == "client_credentials"
    assert env["KEYCLOAK_CLIENTID"]["value"] == "mic3-realm-configurator"
    assert env["KEYCLOAK_LOGINREALM"]["value"] == "mic3"
    assert env["KEYCLOAK_SKIPSERVERINFO"]["value"] == "true"
    deployment = find_resource(load_yaml_documents(KEYCLOAK / "application.yaml"), "Deployment", "mic3-keycloak")
    assert ":" + env["KEYCLOAK_VERSION"]["value"] + "@" in container(deployment)["image"]
    assert env["KEYCLOAK_CLIENTSECRET"]["valueFrom"]["secretKeyRef"] == {
        "name": "mic3-keycloak-reconciler", "key": "client-secret",
    }
    assert env["IMPORT_FILES_LOCATIONS"]["value"] == "file:/config/*"
    assert env["IMPORT_VALIDATE"]["value"] == "true"
    assert env["IMPORT_CACHE_ENABLED"]["value"] == "false"
    assert env["IMPORT_REMOTESTATE_ENABLED"]["value"] == "true"
    assert env["IMPORT_VARSUBSTITUTION_ENABLED"]["value"] == "true"
    assert env["LOGGING_LEVEL_ROOT"]["value"] == "INFO"
    assert all("TRACE" not in str(entry).upper() for entry in env.values())
    secret_names = {
        entry["valueFrom"]["secretKeyRef"]["name"]
        for entry in env.values()
        if "valueFrom" in entry
    }
    assert secret_names == {"mic3-keycloak-reconciler"}
    assert {volume["name"] for volume in pod["volumes"]} == {
        "realm-config",
        "temporary-files",
    }
    realm_volume = next(
        volume for volume in pod["volumes"] if volume["name"] == "realm-config"
    )
    assert realm_volume["configMap"]["name"] == "mic3-keycloak-realm"


def test_api_receives_oidc_settings_from_the_dedicated_secret() -> None:
    deployment = find_resource(
        load_yaml_documents(OKD / "application-template.yaml"), "Deployment", "mic3-api"
    )
    env = environment_by_name(deployment)

    for variable, key in (
        ("OIDC_ISSUER_URL", "issuer-url"),
        ("OIDC_AUDIENCE", "audience"),
    ):
        assert env[variable]["valueFrom"]["secretKeyRef"] == {
            "name": "mic3-oidc-config",
            "key": key,
        }


def test_migration_job_runs_only_alembic_with_mic3_database_settings() -> None:
    job = load_yaml_documents(OKD / "migration-template.yaml")[0]
    migration = container(job)
    env = environment_by_name(job)
    assert "name" not in job["metadata"]
    assert job["metadata"]["generateName"] == "mic3-api-migrate-"
    assert job["spec"]["activeDeadlineSeconds"] == 600
    assert job["spec"]["ttlSecondsAfterFinished"] == 86400
    assert job["spec"]["backoffLimit"] == 0

    assert migration["command"] == [
        "python",
        "-m",
        "alembic",
        "upgrade",
        "head",
    ]
    assert set(env) == {"DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"}
    assert env["DB_HOST"]["value"] == "mic3-postgres"
    assert {
        env[name]["valueFrom"]["secretKeyRef"]["name"]
        for name in ("DB_NAME", "DB_USER", "DB_PASSWORD")
    } == {"mic3-postgres-credentials"}


def test_release_workloads_share_the_image_parameter() -> None:
    api = load_yaml_documents(OKD / "application-template.yaml")[0]
    migration = load_yaml_documents(OKD / "migration-template.yaml")[0]
    assert container(api)["image"] == container(migration)["image"] == "${IMAGE_REF}"
    for name, resource, account in (
        ("application", api, "mic3-api-runtime"),
        ("migration", migration, "mic3-api-migration"),
    ):
        template = yaml.safe_load((OKD / f"{name}-template.yaml").read_text(encoding="utf-8"))
        assert {p["name"] for p in template["parameters"] if p.get("required")} == {
            "IMAGE_REF", "RELEASE_VERSION", "SOURCE_COMMIT",
        }
        assert resource["metadata"]["annotations"] == {
            "delivery.mic3.io/version": "${RELEASE_VERSION}",
            "delivery.mic3.io/image": "${IMAGE_REF}",
            "delivery.mic3.io/commit": "${SOURCE_COMMIT}",
        }
        assert resource["spec"]["template"]["metadata"]["annotations"] == resource["metadata"]["annotations"]
        pod = resource["spec"]["template"]["spec"]
        assert pod["serviceAccountName"] == account
        assert pod["automountServiceAccountToken"] is False
    service = find_resource(load_yaml_documents(OKD / "networking.yaml"), "Service", "mic3-api")
    selector = service["spec"]["selector"].items()
    assert selector <= api["spec"]["template"]["metadata"]["labels"].items()
    assert not selector <= migration["spec"]["template"]["metadata"]["labels"].items()
    assert api["spec"]["selector"]["matchLabels"] == {"app.kubernetes.io/name": "mic3-api"}


def test_manifests_do_not_commit_cluster_specific_or_secret_resources() -> None:
    paths = [
        OKD / "application-template.yaml",
        OKD / "postgres.yaml",
        OKD / "migration-template.yaml",
        OKD / "networking.yaml",
        OKD / "deployer-template.yaml",
        KEYCLOAK / "prerequisites.yaml",
        KEYCLOAK / "application.yaml",
        KEYCLOAK / "configure.yaml",
    ]

    for path in paths:
        for resource in load_yaml_documents(path):
            assert resource["kind"] != "Secret"
            assert "namespace" not in resource["metadata"]
            if resource["kind"] == "Route":
                assert "host" not in resource["spec"]
