"""OIDC invariants shared by local and hosted public clients."""


def assert_oidc_client(client):
    assert client["publicClient"] and client["standardFlowEnabled"]
    assert client["directAccessGrantsEnabled"] is False
    assert client["attributes"]["pkce.code.challenge.method"] == "S256"
    assert set(client["defaultClientScopes"]) == {"basic", "profile", "email", "web-origins"}
    mapper, = client["protocolMappers"]
    assert mapper["protocolMapper"] == "oidc-audience-mapper"
    assert mapper["protocol"] == "openid-connect" and mapper["consentRequired"] is False
    claims = mapper["config"]
    assert claims["included.client.audience"] == "mic3-api"
    assert claims["access.token.claim"] == claims["introspection.token.claim"] == "true"
    assert claims["id.token.claim"] == claims["lightweight.claim"] == "false"
