# Open-Source Radar

**A cloud application for discovering GitHub projects by topic and repository activity.**

APAN 5450 Cloud Computing · **Ben Hsiao (jh5133)** · December 14, 2026  
Individual project under the arrangement approved by the professor.

[**Open the live demonstration**](https://r5b33dr0t9.execute-api.us-east-1.amazonaws.com/?mode=weekly) · [Course evidence guide](docs/EVIDENCE.md) · [Code walkthrough](docs/CODE_GUIDE.md) · [Cost analysis](docs/COST_ANALYSIS.md)

## Start here for assessment

| Review question | Where to look |
| --- | --- |
| What does the application do? | The three views below, or the live demo |
| Was more than 1 GB meaningfully processed? | [Data provenance](#data-provenance) and [S3/Athena evidence](docs/EVIDENCE.md#historical-processing) |
| How do AWS services connect? | [Architecture](#architecture) and the [operations guide](docs/OPERATIONS.md) |
| Where is the implementation? | [File-by-file code guide](docs/CODE_GUIDE.md), [`radar/`](radar), [`infra/`](infra), and [`tests/`](tests) |
| What was tested? | [Validation](#validation) and the dated course receipts |
| How can I run it without the lab? | [Local demonstration](#run-the-preserved-demo-locally) |
| What did the project cost? | [AWS/GCP scenarios](docs/COST_ANALYSIS.md) and [14-day extension assumptions](docs/extension-plan.json) |

The report, PDF presentation, full AWS evidence archive, and recorded demonstration are submitted separately through the course. This repository is the browsable source companion; AWS console screenshots and operational receipts remain in the course submission.

## Purpose and three views

Developers evaluating AI agents, retrieval-augmented generation (RAG), Model Context Protocol (MCP), and developer tools need a manageable shortlist. Radar groups active repositories by topic and makes each ranking's source and time window visible. Reducing research time is a business hypothesis; time savings and independent human relevance have not been measured.

| View | What it shows | Important interpretation |
| --- | --- | --- |
| **Discovery** | 120 current repositories selected from 663 distinct search candidates, with 302 eligible candidates | The proposed growth score needs two comparable observations at least seven days apart. Current growth scores remain unscored. |
| **Recent stars** | 39 qualified repositories from 40 sampled out of the 120 tracked repositories, for the GitHub week beginning December 6, 2026 | Counts stars created in that provider week that remained active at retrieval. These are retained additions, not net growth or a complete GitHub ranking. |
| **Historical** | 1,000 results for February 8, 2023, using GH Archive WatchEvents and the preceding seven UTC days | This is a fixed historical replay. Event spikes may reflect automation or coordinated activity; they do not establish repository quality. |

Topics can overlap. The deployed publication contains **11 board partitions and 1,379 placements**, not 1,379 distinct current repositories. Historical and current views use separate source periods.

## Architecture

```mermaid
flowchart TB
  GH[GH Archive: 192 hourly files] --> ETL[EC2 batch ETL]
  API[GitHub REST API] --> COL[EC2 repository collection]
  ETL --> S3[Private S3: raw data, Parquet, manifests]
  COL --> SNAP[Versioned snapshots in S3]
  S3 --> ATH[Athena queries using Glue Data Catalog]
  ATH --> PUB[EC2: validate and publish rankings]
  SNAP --> PUB
  PUB --> DDB[DynamoDB: versioned boards and active pointer]
  B[Browser] --> GW[API Gateway HTTP API: HTTPS]
  GW --> L[Lambda: FastAPI and static frontend]
  L -->|Versioned reads| DDB
  SSM[Systems Manager] -. Administration .-> ETL
  ETL -. Logs .-> CW[CloudWatch]
  L -. Logs .-> CW
```

The original deployment ran batch jobs and Nginx/FastAPI on one EC2 host. The final assessment endpoint packages the same serving application in Lambda and reads the existing DynamoDB publication. Its request path does not call EC2, S3, or Athena. Historical processing remains part of the implemented AWS pipeline.

- **S3, Glue and Athena:** date-partitioned Parquet supports historical SQL and count reconciliation without a continuously running database server. Glue supplies catalog metadata; no Glue ETL job is claimed.
- **DynamoDB:** precomputed, immutable board versions support keyed reads and consistent pagination. Publication verifies writes before changing the active pointer.
- **API Gateway and Lambda:** a shared HTTPS origin serves the frontend and API. The function has no customer VPC attachment.
- **Security and operations:** private encrypted storage, an HTTPS-only S3 policy, EC2 IMDSv2, Systems Manager administration, and CloudWatch logs. The HTTP application accepts GET/HEAD. Lambda invocation permission is scoped to the project API; its inherited LabRole remains broader than a production read-only role.
- **Limits:** the original batch host is a single point of failure. The assessment API targets 2 requests/second with a burst of 10, and Lambda reserves 2 concurrent executions. These controls do not impose a hard financial cap.

## Data provenance

| Historical processing checkpoint | Verified amount |
| --- | ---: |
| GH Archive period | February 1–8, 2023 UTC |
| Hourly input files processed on AWS | 192 |
| Compressed input bytes | **17,399,028,040** (17.40 decimal GB) |
| Curated event rows | **32,273,829** |
| Curated Parquet objects | 192 |
| Curated Parquet bytes | 655,699,508 |
| Ranking-query scan bytes | 649,197,978 |
| Historical board rows | 1,000 |

Raw inputs follow GH Archive's public URL pattern, for example `https://data.gharchive.org/2023-02-01-0.json.gz`. The ETL records hashes, byte counts, and validation results in hourly manifests. Athena reconciled all eight dates before the replay was published. The archive was processed and queried, not just stored or represented by a small sample. The raw 17.40 GB is retained in private Learner Lab S3 rather than committed to GitHub.

See [GH Archive](https://www.gharchive.org/), the manifest summary and verified historical results in the course evidence archive, and [acquisition/replay commands](docs/OPERATIONS.md#backfill-reconcile-and-publish). Current metadata comes from [GitHub repository search](https://docs.github.com/en/rest/search/search#search-repositories); the weekly sample uses [repository star history](https://docs.github.com/en/rest/activity/starring#get-repository-star-history). Metadata can be missing or misleading. Topic and license-metadata filters are not independent relevance, legal, or security reviews.

## Run the preserved demo locally

Python **3.11 or later** is required. These steps use the [saved public API responses](fixtures/README.md), require no AWS account, and make no fresh GitHub API calls. Installing dependencies requires internet access.

```sh
git clone https://github.com/BBBB1231/open-source-radar.git
cd open-source-radar
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]' mangum==0.22.0
python scripts/prepare_local_demo.py
unset RADAR_TABLE RADAR_BUCKET
export RADAR_INDEX_PATH="$PWD/data/review-demo/index.json"
python -m uvicorn radar.web:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000/?mode=weekly**. The script installs a frozen copy of the publicly served board values and preserves their version identifier; it does not reproduce the AWS processing run or its cloud deployment. `/health` checks the process; `/api/status` reports index readiness and provenance.

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`, clear `RADAR_TABLE` and `RADAR_BUCKET` from the session, and set `$env:RADAR_INDEX_PATH` to the full path of `data\review-demo\index.json` before starting Uvicorn.

## Validation

```sh
python -m pytest -q
```

The tests use local fixtures and AWS SDK stubs; they do not require an AWS deployment. Install the optional Mangum dependency as above to include the Lambda tests. The full local suite has **79 passing tests** at the repository preparation checkpoint. Keep that separate from the following deployment evidence:

| Dated checkpoint | Result | Evidence |
| --- | --- | --- |
| Original EC2 weekly release, December 14 | 53 tests passed; verified three-mode publication | `weekly-deployment.json` in the course evidence archive |
| Focused local Lambda/web verification | 26 adapter tests plus 4 web tests passed before deployment | [`test_serverless.py`](tests/test_serverless.py) and [`test_web.py`](tests/test_web.py) |
| External AWS assessment endpoint, December 14, 7:32 p.m. New York | 35 requests verified trusted TLS, readiness, method restrictions, and all 1,379 placements across 11 boards | `serverless-public-check.json` in the course evidence archive |

The original short EC2 performance test is not a Lambda benchmark. Human precision@10 remains unmeasured. The public acceptance run occurred during an active Learner Lab session; post-session availability was not independently tested.

The advanced comparison utility, `infra/serverless/check_public.py`, requires the original source snapshots and hash receipts from the separately submitted course evidence archive. It is not required for the local preview or unit tests.

## Availability, cost and scope changes

The live endpoint serves the **December 14 snapshot**, with automatic collection paused. It is configured through **December 28, 2026, 11:59:59 p.m. New York time**, subject to course-account and resource availability. The handler returns HTTP 410 after that deadline. The original EC2 stop schedule remains unchanged. Cleanup is separate, and retained resources can continue billing.

The additional 14-day low-traffic model is **US$5.34** against an **US$8 operating target**, before free allowances. It includes retained project resources and modeled remaining EC2 time. These are estimates, not actual project-attributed bills or enforced caps. The [cost analysis](docs/COST_ANALYSIS.md) separately compares AWS and Google Cloud over the original workload and one-/three-year growth scenarios.

Changes from the proposal include a 120-repository Discovery cohort, EC2 scheduling for collection, an original EC2 IP-certificate endpoint, and a final API Gateway/Lambda read path for assessment. The public repository makes the Lambda deployer's target account an explicit environment setting. Application code and board definitions remain those of the submitted implementation. Infrastructure scripts require an authorized AWS environment and can incur charges; the local demonstration above is the path for code review.

## Individual contribution

| Owner | Responsibilities |
| --- | --- |
| Ben Hsiao (jh5133) | Project requirements and business case; AWS architecture and deployment decisions; data collection and processing; application implementation; validation; cost analysis; documentation and final demonstration. |
