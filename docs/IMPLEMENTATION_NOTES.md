# Open-Source Radar

APAN 5450 Cloud Computing · Individual Learner Lab project

Ben Hsiao (jh5133) · December 14, 2026

Open-Source Radar offers three ways to explore repository activity. **Recent stars** ranks a topic-balanced sample by stars created during a completed GitHub provider week that remained active when retrieved. **Discovery** tracks a bounded sample of active repositories across AI agents, retrieval-augmented generation (RAG), MCP, and developer tools. **Historical** replays public GitHub starring events on February 8, 2023, and compares them with the preceding seven UTC days.

## Current assessment website

[Open the verified HTTPS demonstration](https://r5b33dr0t9.execute-api.us-east-1.amazonaws.com/?mode=weekly). API Gateway HTTP API invokes Lambda, which serves the same frontend and reads the existing DynamoDB publication. This read path does not call the EC2 host. The original EC2 pipeline and its dated evidence remain part of the implementation.

The demonstration is configured through December 28, 2026, 11:59:59 p.m. New York time, conditional on the Learner Lab account and resources remaining available. Automatic collection is paused, so the data remains a clearly dated December 14 snapshot. This is not a guarantee that the course account will remain open. [Deployment, verification and cleanup details](../docs/DEMO_EXTENSION.md).

## Deployment status · December 14, 2026

| Component | Verified state |
| --- | --- |
| GitHub collection | EC2 verified a fresh `licensed-topics-v1` snapshot at 20:57 UTC with 120 tracked repositories from 663 distinct search candidates and 302 eligible candidates. Discovery is collecting the observations required for growth scores. |
| Local archive validation | All 24 February 8 archives went through ETL. They totaled 2,409,640,269 compressed bytes (2.410 GB) and produced 4,434,935 curated event rows across event types. This was a one-day validation of ingestion. |
| AWS Learner Lab | The project created a private S3 bucket, an EC2 host, a DynamoDB table, and an Athena workgroup in `us-east-1`. FastAPI passed its loopback health check. The project's approved public ingress allows TCP 80 and 443, with SSH closed. |
| Eight-day historical replay | AWS processed all 192 raw objects for February 1–8, totaling 17,399,028,040 compressed bytes. It wrote 32,273,829 curated event rows to 192 Parquet objects totaling 655,699,508 bytes. Eight Athena daily row counts reconciled with the manifests. The ranking query reported 649,197,978 scan bytes and the replay produced 1,000 board rows. |
| Initial publication | After a later incomplete refresh held publication, the operator staged the earlier verified Discovery snapshot with the completed Athena replay. At 21:27:59 UTC, the normal publisher advanced the DynamoDB pointer to `491f3186962a4318891bb44e0078bfcd`. It stores six boards and 1,285 rank rows, including 120 distinct Discovery repositories and 1,000 Historical rows. All Discovery scores remain in cold start. |
| Initial public access and performance | A certificate-validating check verified both populated modes, matching versions and pagination. Ten concurrent clients sent 60 requests with zero errors, 106.21 ms p50 and 236.41 ms p95 in the one-location HTTPS test. [Public radar](https://184.197.31.4/?mode=weekly). |
| Recovery | Two simulated publication rejections preserved the active pointer. A real same-host web service restart recovered loopback readiness in 0.932 seconds with the same version. |
| Weekly view deployed | On December 14 at 22:34 UTC, GitHub answered all 40 sampled requests. The December 6 provider week covered 39 repositories, including 12 with positive counts and 27 measured zeros. At 22:44 UTC, EC2 passed 53 tests in 1.17 seconds and published version `f0e1a197da14499481dc4da2f7c879f3`: 11 boards and 1,379 placements. Public HTTPS displays the Recent stars view. Deployment receipt (`weekly-deployment.json` in the separately submitted course evidence archive). |
| Host hardening | Systems Manager verified the separate web user, root ownership of application and runtime paths, active services, and a successful certificate renewal dry run with deploy hooks. |
| Timers and compute safeguards | EC2 confirmed Standard CPU credit mode after the temporary ETL burst. The daily collection timer was disabled at 23:01 UTC on December 14 to preserve the three-mode demonstration. Web serving and certificate renewal remain active. The one-time stop timer remains December 15 at 20:01:39 UTC. Pause receipt (`demo-refresh-paused.json` in the separately submitted course evidence archive). The seven-day estimate allows for 24 total VM hours and seven days of retained storage and IPv4. |

## Run locally

Use Python 3.11 or later from the repository root. These commands collect from the public GitHub API and publish the completed snapshot to the local filesystem.

```sh
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest -q

unset RADAR_BUCKET RADAR_TABLE
python -m radar.cli --data data discover --max-repos 120
python -m radar.cli --data data publish
python -m uvicorn radar.web:app --host 127.0.0.1 --port 8000
```

Open [the local radar](http://127.0.0.1:8000/). `/health` checks the web process. `/api/status` reports index readiness and source metadata. `/api/boards` accepts `topic`, `mode`, `limit`, and `cursor`. The default index path is `data/index.json`. Set `RADAR_INDEX_PATH` if you want the web service to read a different local file. The Discovery collector honors an optional `GITHUB_TOKEN` from the environment. [GitHub REST search documentation](https://docs.github.com/en/rest/search), [GitHub REST rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).

An optional end-to-end local replay downloads and processes all 192 hourly archives. It requires sufficient disk space for the compressed inputs and derived Parquet files. The local replay runs in DuckDB and records its engine in the resulting metadata.

```sh
python -m radar.cli --data data ingest --start 2023-02-01 --end 2023-02-08
python -m radar.cli --data data replay --local --start 2023-02-01 --target 2023-02-08
python -m radar.cli --data data publish
```

## How the boards rank repositories

**Recent stars.** The displayed count is the number of stars created during the selected GitHub week that remained active at retrieval. GitHub omits stars subsequently removed. Provider day boundaries can differ from UTC. The December 6–12 sample scored 39 of 120 tracked repositories, from 40 sampled across four topics. One repository was too young to cover the week. The highest observed count in this sample was 46 for `vstorm-co/agenticos`. This one-time collection does not change the Discovery score. [GitHub star-history API](https://docs.github.com/en/rest/activity/starring#get-repository-star-history) · [GitHub's explanation of removed stars](https://github.com/orgs/community/discussions/206104) · Collection evidence (`star-history-demo.json` in the separately submitted course evidence archive)

**Discovery.** The default collection cap is 120 repositories. The collector looks at up to 100 results for each combination of four topics and two repository-age groups. Candidates are public, non-fork, non-archived repositories with fewer than 5,000 stars and a push within the trailing 30 days. The `licensed-topics-v1` policy requires a description, detected language, usable GitHub SPDX metadata, and evidence in the name or description for each displayed topic. Missing metadata can exclude relevant repositories. License and security status require separate review. [GitHub repository search qualifiers](https://docs.github.com/en/search-github/searching-on-github/searching-for-repositories).

When two complete observations of a repository are at least seven days apart, Radar computes the net change in its observed star count per elapsed day. The score is `100 × (0.60 G + 0.25 A + 0.15 F)`. `G` is the share of positive rates in the board at or below the repository's rate, or zero when its rate is nonpositive. `A = exp(-days since last push / 30)` and `F = exp(-repository age in days / 90)`. New observations show the latest observed star count and wait for a baseline. Unscored rows follow scored rows and are ordered by push recency, then total stars.

**Historical.** The ETL projects all valid event types to Parquet. The replay query deduplicates matching event records and aggregates `WatchEvent` counts by repository and UTC archive date. The ranking uses `target-day WatchEvents / (1 + mean daily WatchEvents from February 1–7)`. Repositories need at least five observed events on February 8. The board shows up to 1,000 results. A WatchEvent records a starring action. The replay counts those observed actions. Net star growth requires observing differences in total star counts. [GH Archive](https://www.gharchive.org/), [GitHub WatchEvent documentation](https://docs.github.com/en/rest/using-the-rest-api/github-event-types#watchevent).

## Cloud design

```text
GitHub REST API ──> collection job ──> snapshots in S3 ────────┐
                                                             │
GH Archive ──> EC2 ETL ──> S3 raw inputs, manifests, Parquet    │
                              └────────> Athena replay ──────┤
                                                             ▼
                                               DynamoDB versioned boards
                                                             │
                                                             ▼
                                  API Gateway HTTP API → Lambda/FastAPI
                                  (original EC2/Nginx endpoint retained)
```

An hourly manifest records the archive URL, bytes, hashes, validation counts, and object keys. Athena reconciles daily input rows against the completed manifests before using the derived ranking. Publication writes and verifies immutable board versions before advancing one DynamoDB pointer. API pagination is pinned to the first page's version. [Operations and demo runbook](../docs/OPERATIONS.md), [AWS and Google Cloud cost assumptions and primary sources](../docs/cost-sources.json).

## Individual project responsibilities

I completed this project under the individual arrangement approved by my professor.

| Owner | Responsibility |
| --- | --- |
| Ben Hsiao (jh5133) | Requirements, business case and scope; cloud architecture and security; data acquisition and processing; application implementation; Learner Lab deployment and operations; validation; cost analysis; final documentation and presentation. |

[Demo and reproduction instructions](../docs/OPERATIONS.md)
