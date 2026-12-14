<!--
SPDX-FileCopyrightText: 2026 Fraunhofer-Gesellschaft e.V.

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# MIC3 platform architecture

MIC3 will provide a common API to request, track, reuse, and retrieve results
from independent scientific models. This document records intended architecture;
[local project status](../../PROJECT_STATUS.md) (Git-ignored) owns implementation order and evidence.
The model catalog, EU-MFA parameter validation and atomic run/outbox submission
are implemented, together with Kafka, outbox publication, database-backed run
acceptance and an execution worker. Kubernetes execution and artifact persistence
are deployed locally and on EOSC. Authenticated API submission and a personal SSE feed are implemented;
shared-result reuse remains deferred.
Artifacts use Helm-managed AIStor and MinIO Client copy; broader operational
qualification remains open. See local project status for evidence and next steps.

## Components and boundaries

```mermaid
flowchart LR
    user[User] -. sign in .-> idp[Keycloak / OIDC]
    user --> api[FastAPI]
    api --> db[(PostgreSQL: state + outbox)]
    db --> publisher[Outbox publisher]
    publisher --> kafka[Kafka]
    kafka --> worker[Worker]
    worker --> db
    db -. LISTEN / NOTIFY .-> api
    api -. personal SSE .-> user
    worker --> jobs[Kubernetes Jobs: model containers]
    jobs --> storage[(Persistent artifacts)]
    worker --> storage
    api --> storage
```

- **FastAPI** owns synchronous authentication/authorization, CRUD, run admission,
  result lookup, and retrieval. SQLAlchemy manages persistence; Alembic alone
  owns schema evolution. The API must not receive model Job permissions.
- **PostgreSQL** is authoritative for users, run identity/state, ownership,
  fingerprints, artifact references, and outbox records. Kafka transports events;
  it does not replace application storage or cache scientific results.
- **Kafka** is required by the event-driven architecture. A publisher delivers
  committed outbox events; consumers use stable identifiers to load authoritative
  state. Events must not carry user tokens, large datasets, or output files.
  The acceptance worker advances consumption only after PostgreSQL commits a run
  outcome or a rejection. Invalid messages are recorded by topic, partition and
  offset with a controlled diagnostic, without raw payloads. Replayed requests
  reuse existing acceptance; persistence failures leave Kafka progress unchanged.
- **The worker** owns model execution orchestration, Kubernetes interaction,
  lifecycle recovery, and output collection. It receives minimal Job RBAC and
  separate database permissions. Workers do not create or migrate schemas.
- **Scientific models** run in independent containers with their own language and
  dependencies. API, worker, model images, and infrastructure remain separately
  deployable even if maintained in one repository.
- **Persistent artifact storage** uses self-hosted AIStor; no managed S3 service
  was confirmed for this EOSC allocation. Only AIStor mounts its persistent PVC.
  Model Jobs write to temporary `emptyDir`; a MinIO Client container copies the
  output tree to isolated prefixes grouped by model and full image SHA. New manual
  Jobs use `<model>/sha256-<digest>/<run-id>/outputs/`, making all runs
  of an obsolete image removable under one prefix. The run ID belongs to MIC3,
  not Kubernetes; Job/Pod identifiers are diagnostic metadata only. Existing objects
  under the older layout are not moved by this change. PostgreSQL records artifact
  references; authorized API downloads use object storage, not a shared mount.
  Pod loss before copy can lose outputs; failed copies can leave partial objects.
  Retention, backups, and admission limits remain explicit concerns. Logs are not
  uploaded by this flow; their retention depends on Pods or cluster logging.

## Model integration contract

Model-specific execution choices live in the release's `execution_definition`
JSONB document. It contains a `modes` map; each named mode defines arguments,
working directory and output directory. Optional `required_outputs` lists exact
relative file paths used for output verification; missing or empty lists are valid.
These requirements are separate from computation identity. EU-MFA initially
declares buildings only, without a required-output list.
The application validates mode selection against that release's map and resolves
its invocation. No Python class repeats EU-MFA's mode names or command paths.
The contract is language-independent; it can describe Python or GAMS invocations.
Scientific parameter binding and input-file preparation remain separate future
integration behavior, added when concrete model requirements exist. Unknown
request fields are rejected today rather than silently ignored.

Reserve **Model Adapter** for future transformations between models, including
units, dimensions and formats with source provenance. Workflow orchestration
will own dependencies and scheduling; workers own execution. Keep scientific
dependencies out of the API and upstream source unchanged.

The catalog separates `models` from `model_releases`. The pinned image reference
identifies a model build; no separate display-version field is stored. Operator
registration inserts a new model/image entry or updates its existing execution
JSONB and model display name. There are no catalog revisions or per-run execution
snapshots. A mode's invocation and output requirements cannot be changed or removed
while accepted queued/running runs reference it. Registration and acceptance take
the same release-row lock to serialize that decision; acceptance locks the release
before the run. Display names and unrelated modes remain editable. Terminal runs
do not block edits. Updating the same
image does not create another release. New image references create new releases.
Registration does not implicitly delete runs, events or artifacts. Operators must
remove incompatible old runs/outputs when changing catalog behavior; old run
fingerprints are not recomputed. This deliberately does not promise historical
replay after editing a release. Acceptance compares the saved payload with the release and
marks incompatible queued runs failed with `execution_definition_changed`.
Dispatch rechecks compatibility too. Historical records are not
silently migrated or resubmitted.

`integrations/eu_mfa/release.json` is maintained catalog input, not a runtime
fallback. PostgreSQL is authoritative after explicit registration. The
`model-job-values --run-id` operator command reads a persisted queued run and
its catalog invocation and exports values for the manual Job chart. It rejects
changed execution definitions whose resolved payload no longer matches the run.
Separate model Helm values are no longer maintained. An example request lives under the integration's
`examples` directory and is not used to drive tests or runtime validation.
The public `GET /models` endpoint exposes each release's parameter metadata,
including its modes, along with the release ID and pinned image reference.
Metadata and submission validation derive from the same release definition.

Runs store a release reference and effective parameters. Their fingerprint hashes
the selected invocation, not unrelated modes in that release. Resource limits and
Kubernetes settings remain operational configuration. No `model_operations`
table or generic scientific configuration language is introduced; JSONB can be
normalized later when actual model patterns justify it.

Model onboarding must establish a pinned source/image, reproducible dependencies,
one batch invocation, accepted inputs/configuration, expected outputs and failure
behavior, resource measurements, and a repeatable baseline. Scientific acceptance
belongs with the model owners; a zero exit code alone is insufficient.

## Execution and recovery

The sequence below applies after authorization, validation, and reuse/admission
checks determine that a new execution is required. Public request/response
schemas will be defined in their implementation milestone. Save effective parameters
and a model-release reference with the run; atomically insert an outbox event
containing its ID. The publisher sends that event to Kafka; the worker loads the
saved configuration and creates the Job. Kafka does not read PostgreSQL itself.

Current submission uses internal `register-model-release`, `submit-run` and
`show-run` commands. Runs have optional `requested_by` attribution to a MIC3 user;
anonymous submissions require no synthetic account. Run and outbox inserts share
one transaction. Events contain stable event/run IDs, type, creation time and a
nullable publication time. A separate publisher sends acknowledged, versioned
`run.requested` records to Kafka and records publication in PostgreSQL; replay
after acknowledgement but before database commit retains the same event ID.
Identical submissions remain separate queued runs and events. Terminal
`run.succeeded`/`run.failed` events use `mic3.run.events.v1`; requests use
`mic3.run.requests.v1`. Authenticated submission derives ownership from the local
principal; API admission bounds queued/running work, while the operator CLI keeps
its bypass. Detail permits owner/admin access; listing and SSE are personal-only.
Attempt tracking remains deferred.
The CLI requires operator database access.

Acceptance uses the existing `runs` record: nullable `accepted_at` records durable
acceptance, and nullable `failure_code` records a controlled failure reason.
It creates no separate execution identifier or specification JSON. Repeated
acceptance returns the existing outcome; running/terminal runs are never made
eligible again. A matching queued run stays queued after acceptance until a
dispatcher starts it. Database errors roll back without marking the run failed.
The worker runs acceptance only by default; `--execute` also enables a supervised
execution loop. PostgreSQL serializes capacity allocation (default one), protects
per-run reconciliation, and stores dispatch intent before Job creation. Runs keep
their namespace, Job UID and completion time; there are no execution snapshots.
Jobs use `mic3-run-<run UUID>` and are adopted only after identity/specification
checks. A missing recorded Job is a failure, never an automatic scientific rerun.

Output verification requires successful model/upload completion and at least
one nonempty uploaded file by default. Where `required_outputs` is supplied, all
listed files must also exist and be nonempty; additional files are permitted.
This checks artifact availability, not scientific correctness. The copy container
skips transfer for an empty directory, leaving the worker to report the output
contract failure. Read-only storage access supplies keys and sizes; ETags are not
checksums. Terminal state, collected artifact references and a terminal outbox
event commit together. Completed Jobs remain available for inspection.

```mermaid
sequenceDiagram
    participant Client
    participant API
    participant DB as PostgreSQL
    participant Events as Outbox publisher + Kafka
    participant Worker
    participant Jobs as Kubernetes
    participant Storage as Artifact storage
    Client->>API: Request execution
    API->>DB: Commit run + outbox event atomically
    API-->>Client: Run identifier and queued status
    Events->>DB: Read committed outbox
    Events->>Worker: Execution event identifying run
    Worker->>DB: Load state and claim eligible work
    Worker->>Jobs: Create/recover Job when capacity allows
    Jobs-->>Worker: Execution status
    Jobs->>Storage: Copy output tree with mc
    Worker->>Storage: Check required artifacts
    Worker->>DB: Persist outcome/artifact references + lifecycle outbox event
    Worker->>Jobs: Allow cleanup after required collection
```

One run represents one execution. A failed execution marks that run failed;
retrying submits a new run ID, even for identical inputs. Partial uploads stay
under the failed run prefix and cannot satisfy result lookup. No resumption or
multiple-attempt lifecycle is planned initially. Manual Job export does not
launch work or update run status; do not launch the same run twice.

Publication and consumption may repeat. Dispatch must remain idempotent across
worker crashes and repeated events, including a crash between Job creation and
recording its identity. Recovery must find existing execution rather than start
another. Persist failures too; distinguish successful computation from successful
output collection. Do not report reusable success until required artifacts exist.

Bound admitted work and concurrent executions globally and per user. Queued runs
remain durable platform work; do not create a Kubernetes Job for every waiting
request. Apply configurable CPU, memory, temporary-storage, runtime, and admission
bounds. Cluster quotas are a final guard, not the admission policy.

Completed Job/Pod objects are temporary diagnostics, not run history. Preserve
outcomes and required artifact references before automated cleanup. Durable log
collection is separate work, not provided by the current copy flow.
Choose cleanup/retention periods against throughput and object/storage quotas;
retaining every completed Job for a day is not a universal default. Failed runs
may retain diagnostics longer, within explicit limits.

## Shared result reuse and optional Redis

Persisting a result makes it retrievable; reuse avoids another equivalent model
execution. Implement reuse once in the platform. A release mode is a template: it
resolves, with the effective parameters, into a *resolved run* (image, invocation,
inputs). Only the resolved run is hashed, so model templates may change shape (other
entry points, configuration files, inputs) without changing the fingerprint rules.
Fingerprint v2 hashes canonical JSON `{"v": 2, "image": "sha256:<hex>", "run":
<invocation>, "inputs": {}}`. Keys are sorted, separators fixed and non-finite numbers
rejected. The image is its content digest without the registry location. Mode labels,
model and release IDs, requester, timestamps, limits and output checks are excluded,
so two labels that resolve to the same run share results. Runs store the payload
(`runs.fingerprint_payload`); acceptance and dispatch compare it with what the
release resolves to now instead of recomputing the hash. Version-1 runs have no
payload and are never reused. EU-MFA's bundled inputs are covered by the image
digest. External input content identities and relevant seeds must be included in
`inputs` when such inputs are introduced; changing external data or stochastic
behavior must not silently reuse stale results.

Reuse is decided when the execution loop claims the oldest accepted run, not at
acceptance, because only the execution side can list stored files. Claims are
serialized by one advisory lock. In order:

1. A run whose stored payload no longer matches its release fails with
   `execution_definition_changed`.
2. Unless the request set `"reuse": false`, a succeeded executor run with the same
   fingerprint whose recorded files all still exist with their recorded sizes is
   reused: the run succeeds immediately with `reused_from_run_id` set, no Job and
   no copied files. Missing files skip that source; operators delete whole run
   prefixes by hand. This needs no capacity slot.
3. A running executor with the same fingerprint is attached to: the run becomes
   `running` with `reused_from_run_id` set and ends with the executor's outcome and
   failure code. Attached runs take no capacity. `reuse: false` runs attach too,
   since a running Job is a fresh execution; each fingerprint has at most one
   running executor (a partial unique index backs this).
4. Otherwise the run starts its own Job when capacity allows.

Failed runs are never reused. Reads of a run with `reused_from_run_id` show the
source run's files.

The reuse policy shares qualified bundled-data results across all
visitors, including anonymous visitors. `requested_by` is attribution, not an
access policy. Future private inputs/results require visibility and authorization
at both lookup and download boundaries. S3 stores files while PostgreSQL identifies
matching computations. A matching fingerprint alone does not prove usable outputs.

- Return an equivalent successful result only when its artifacts remain available
  and the requester is authorized to access it.
- Reference equivalent queued/running work where permitted. Enforce duplicate
  prevention atomically in PostgreSQL, including concurrent submissions.
- Failed runs and expired/missing outputs cannot satisfy a successful-result lookup.
  Artifact retention and fingerprint invalidation are explicit lifecycle behavior.
- Keep result lookup behind a focused application boundary, separate from routes
  and integrations. Initially use indexed PostgreSQL lookups and persistent artifacts.

Redis may later cache fingerprint-to-run lookups, summaries/parsed views, or serve
distributed rate limiting when justified. It does not replace Kafka, PostgreSQL,
or output storage. Disposable result-cache misses fall back to durable data;
authorization and execution correctness must not depend on cache availability.
Adding Redis still requires invalidation, expiry, memory/failure policies, and
tests. Do not introduce an unused generic cache framework now.

## Personal run notifications

`GET /runs/events` maintains one authenticated personal feed per client connection.
Each API process has one shared PostgreSQL LISTEN connection and a bounded local
dispatcher. Migration 0006 adds a security-invoker function and triggers on public
run state and artifact changes; notifications contain only run IDs and are delivered
after commit. The API rereads authoritative run details and sends them only to the
owner, including when the connected user is an administrator. Existing GET-by-ID
admin access is separate from the personal feed.

The initial snapshot includes all active owned runs and the newest 50 terminal
runs. Commit notifications wake subsequent reads; no periodic run-status polling
or Kafka consumer runs in the API. Listener recovery and client reconnect use fresh
snapshots, not durable replay. Bounded queues coalesce updates per run; overflow
requires reconnect. Terminal updates leave the shared feed open. Token expiry,
inactive accounts, disconnects and infrastructure failure end the connection.
Ordinary database sessions are short-lived; LISTEN uses a separate autocommit
connection. Runtime roles need no elevated permissions. Notification failure can
fail the enclosing write, so the listener must never retain a transaction while idle.

Kafka remains the durable execution transport. Using it for this feed would require
additional lifecycle events, consumer credentials/dependencies and per-process
broadcast delivery (a single shared consumer group would distribute rather than
broadcast). PostgreSQL notifications fit the current latest-state contract without
a new service or event-history schema.

## Identity and security

Keycloak owns credentials and its separate database; MIC3 depends on OIDC
standards, not Keycloak-specific APIs or tables. The API validates JWT signature,
issuer, audience, and expiry using externally configured discovery/signing keys.
Internal UUID users map unique `(issuer, subject)` identities; email is mutable
profile data. JIT provisioning grants only `member`. Bootstrap administrators
through controlled commands/configuration and enforce local roles/ownership.

MIC3 stores no passwords or access/refresh tokens. Missing/invalid identity yields
`401`, insufficient permission `403`. Keep `/health` public and dependency-free;
`/ready` represents PostgreSQL readiness. Other identity providers can be brokered
later without changing the API's identity boundary. Use environment configuration
and Secrets, never embedded hosts, credentials, or private keys.
