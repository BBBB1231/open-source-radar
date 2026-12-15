# Code review guide

Start with the data flow, then read the API and its tests. The application separates collection and ranking from the read-only serving path.

| File | Responsibility | What to inspect |
| --- | --- | --- |
| [`radar/cli.py`](../radar/cli.py) | Commands for collection, ingestion, replay and publication | Complete-input gates and combining the three boards before publication |
| [`radar/github_ingest.py`](../radar/github_ingest.py) | Current repository discovery | Bounded search, metadata policy, topic checks and comparable observations for growth |
| [`radar/star_history.py`](../radar/star_history.py) | Completed GitHub weekly sample | Cohort selection, response validation and the retained-star definition |
| [`radar/history.py`](../radar/history.py) | GH Archive acquisition and ETL | Hourly source URLs, manifests, validation, deduplication and Parquet output |
| [`radar/aws_pipeline.py`](../radar/aws_pipeline.py) | AWS data processing and publication | S3/Glue/Athena integration, reconciliation and DynamoDB version switching |
| [`radar/web.py`](../radar/web.py) | FastAPI read API | Public-field allowlist, readiness checks, version-pinned cursors and bounded queries |
| [`radar/static/`](../radar/static) | Browser interface | Three modes, topic filters, provenance labels and pagination |
| [`radar/jobs.py`](../radar/jobs.py) | EC2 scheduled-job entry point | Job execution and failure reporting; automatic collection is currently paused |
| [`infra/serverless/radar_lambda.py`](../infra/serverless/radar_lambda.py) | Lambda adapter | API Gateway payload 2.0, GET/HEAD handling, headers and configured expiry |
| [`infra/serverless/deploy.py`](../infra/serverless/deploy.py) | Reviewable assessment endpoint deployment | Explicit target account, private preflight, restricted API invocation and limits |
| [`infra/prepare.py`](../infra/prepare.py) | Initial Learner Lab resources | Project tags, private S3, encrypted volume, IMDSv2 and initially closed ingress |
| [`infra/`](../infra) | Deployment, hardening and verification utilities | Host setup, HTTPS, monitoring, stop timer and recovery checks |
| [`tests/`](../tests) | Local regression suite | Fixtures and SDK stubs for incomplete data, ranking, API validation and Lambda behavior |
| [`scripts/prepare_local_demo.py`](../scripts/prepare_local_demo.py) | Reviewer convenience script | Installs the saved public API responses for an offline preview |

## Publication and serving

1. Collection and ETL create completed source artifacts and manifests.
2. Historical replay reconciles coverage before producing a ranked result.
3. The publisher validates supplied inputs and writes a new immutable board version.
4. After verifying the writes, it advances the active pointer.
5. API pagination retains that version to avoid mixing releases between pages.

A failed refresh must preserve the previous valid publication. The recorded incomplete refresh and rejection exercises are described in the [operations guide](OPERATIONS.md). The tests use local fixtures and AWS SDK stubs, so running them does not deploy infrastructure.

## Reproduction boundaries

- The root README's **local demonstration** loads the published board values saved from the public HTTP API. It does not claim to repeat the full historical ETL.
- The **archive replay** commands in the operations guide download/process all 192 input files and require sufficient storage. AWS execution additionally requires authorized lab access and incurs usage.
- The original `uv.lock` records the application environment. Mangum is an additional optional serving adapter; install it explicitly for all 79 tests. The Lambda ZIP has its own [pinned serving requirements](../infra/serverless/requirements.txt).
- Deployment scripts preserve the course's specific table name, region, snapshot checks and expiry. They are implementation artifacts, not a general one-click provisioning product. The public Lambda deployer requires `RADAR_AWS_ACCOUNT_ID`; it never silently targets the student's original account.
- This repository adds a review guide, a local preview helper and that explicit account setting. The deployed application and submission artifacts remain unchanged.
