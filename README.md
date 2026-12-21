# mic3-api

MIC3 runs independent scientific models on Kubernetes. FastAPI authenticates
users through OIDC and records submissions in PostgreSQL. The outbox publisher
and Kafka worker dispatch Jobs and verify results in AIStor.

Use `POST /runs` to submit, `GET /runs` for personal history and `GET /runs/events`
for live updates. Owners and admins can inspect `GET /runs/{id}` and download
successful results through each file's `download_url` or the full ZIP at
`GET /runs/{id}/artifacts/download`. Reused runs share stored files.
See [download setup](docs/setup-and-deployment.md#result-downloads).

## Local quickstart

Use Python 3.13 in an activated environment and Docker with Linux containers.
Run from the repository root:

```powershell
python -m pip install -r requirements-dev.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Set distinct local-only database and Keycloak passwords in `.env`; never use
EOSC credentials. Then start the dependencies and host-based API:

```powershell
docker compose up -d --wait postgres keycloak
docker compose run --rm keycloak-config
python -m alembic upgrade head
python -m uvicorn mic3_api.main:create_app --factory --reload
```

Use [Swagger UI](http://localhost:8000/docs) for endpoints and schemas. See the runbook for
[Postman login](docs/setup-and-deployment.md#login-and-smoke-checks) and
[tests](docs/setup-and-deployment.md#tests).

## Documentation

- [Project status](PROJECT_STATUS.md) (local, Git-ignored): current capabilities, unfinished work, and implementation order.
- [Architecture](docs/architecture/prd.md): component boundaries, Kafka execution, model adapters, and result reuse.
- [Setup and deployment](docs/setup-and-deployment.md): releases, debugging, and essential operations.
- [Agent instructions](AGENTS.md) (local, Git-ignored): engineering constraints and validation expectations.

The distribution/service name is `mic3-api`; the Python package is `mic3_api`.
Reinstall the package after changing its metadata.
