# Current assessment endpoint

Use https://r5b33dr0t9.execute-api.us-east-1.amazonaws.com/?mode=weekly for grading. The December 14 serverless extension reads the same frozen DynamoDB publication without EC2 web serving. See [the extension runbook](DEMO_EXTENSION.md) for the configured December 28 New York deadline, actual checks, and account-availability conditions. Instructions below describe the original EC2 ingestion/deployment and its retained evidence; the original host stop schedule is unchanged.

# Open-Source Radar operations

At the initial December 14, 2026 publication, the full historical backfill and Athena replay were complete. DynamoDB version `491f3186962a4318891bb44e0078bfcd` served 120 distinct Discovery repositories and 1,000 Historical rows over public HTTPS. The publisher verified six boards and 1,285 stored rank rows, with overlaps across Discovery topics. Public transport, data delivery, and the short load test passed.

## AWS resources and access

The deployment uses one Amazon Linux 2023 `t3.medium` EC2 instance, a Standard CPU credit baseline, and a 30 GiB encrypted gp3 root volume in `us-east-1`. The designated project resources are tagged `Project=open-source-radar` where supported. The host is in the Learner Lab default VPC and started with no inbound rules. It reaches AWS APIs and the data sources outbound. Access the host through Systems Manager Session Manager. FastAPI binds only to `127.0.0.1:8000`. [AWS Session Manager connection options](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-sessions-start.html).

- **S3.** The project bucket blocks public access, uses SSE-S3, and denies requests made without secure transport. Raw data is under `raw/gharchive/`, curated data under `curated/events/event_date=YYYY-MM-DD/`, manifests under `manifests/`, GitHub snapshots under `snapshots/github/`, and Athena results under `query-results/`.
- **Athena.** The `radar` workgroup enforces the private, encrypted results location, publishes CloudWatch metrics, and caps each query at 2,000,000,000 bytes scanned. The cap applies to query scans over curated data. The raw compressed-input byte total is a separate measurement. [Athena data usage controls](https://docs.aws.amazon.com/athena/latest/ug/workgroups-setting-control-limits-cloudwatch.html).
- **DynamoDB.** The `open-source-radar` on-demand table stores versioned boards and the active pointer. The site uses strongly consistent `GetItem` and `Query` calls against the base table. [DynamoDB read consistency](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html).
- **Identity.** The existing `LabInstanceProfile` attaches the Learner Lab role to the host. The web service and data jobs share that instance identity, whose permissions combine the read and write needs of both. The FastAPI routes are read-only. Separate least-privilege runtime roles would require a deployment with independent service identities. The EC2 metadata endpoint requires IMDSv2.
- **Host ownership in the current install code.** Root owns the application and virtual environment under `/opt/radar`. The collector runs as `ec2-user` and owns `/opt/radar/data`. FastAPI runs as the unprivileged `radar-web` user. Systemd writes service logs under the root-owned `/var/log/radar` directory. The TLS configuration installs Certbot in the separate root-owned `/opt/radar-certbot` environment. `infra/harden-host.sh` applies the ownership and systemd changes to an already installed project host. These OS controls leave the shared AWS instance role in place.

### Install or inspect a host

In the authenticated AWS Learner Lab CloudShell, run the reviewed `infra/prepare.py` after making boto3 available. Running without a flag prints a plan. `--apply` creates the project resources after you review the plan. Keep the generated `deployment-state.json` and command output in private operator storage. The plan contains deployment identifiers.

Extract the reviewed repository source under `/opt/radar` on the project EC2 instance. With the project bucket and table set in the operator's environment, install and inspect the service.

```sh
sudo env RADAR_BUCKET="$RADAR_BUCKET" RADAR_TABLE=open-source-radar   bash /opt/radar/infra/install-host.sh
sudo systemctl status radar-web.service --no-pager
curl --fail --silent http://127.0.0.1:8000/health
curl --fail --silent http://127.0.0.1:8000/api/status
```

The process health endpoint returns `{"status":"ok"}`. Readiness can remain `empty` until the verified index is published. For a private interactive demo, port-forward remote port 8000 through Session Manager to an available local port and open that local address. The Session Manager CLI path uses the AWS CLI plugin. [AWS port-forwarding instructions](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-sessions-start.html#sessions-start-port-forwarding).

## Backfill, reconcile, and publish

Run these commands as the collector user on the project host from `/opt/radar`, using the configured AWS region and project bucket. The initial AWS publication requires a complete Discovery snapshot collected under `licensed-topics-v1` and the February 1–8 Athena replay. The policy checks description, detected language, usable SPDX metadata, and corroboration of displayed topics in the repository name or description. If a backfill is already running, inspect its progress before scheduling another run.

```sh
source /opt/radar/.venv/bin/activate
export AWS_DEFAULT_REGION=us-east-1
export RADAR_BUCKET='<project-private-bucket>'
export RADAR_TABLE=open-source-radar

python -m radar.cli --data data discover --max-repos 120
python -m radar.cli --data data ingest --start 2023-02-01 --end 2023-02-08 --remove-local-raw
python -m radar.cli --data data replay --start 2023-02-01 --target 2023-02-08
python -m radar.cli --data data publish
curl --fail --silent http://127.0.0.1:8000/api/status
```

1. **Check input coverage.** Expect 192 completed UTC hourly manifests across eight calendar dates. Each records the source URL, gzip byte count and SHA-256, and Parquet byte count and SHA-256. It also records the input, valid, duplicate, quarantined, and WatchEvent counts. Invalid rows are quarantined and fail their hour. Local raw files are removed by the flag after their private S3 upload and size verification. A restart reuses a completed hour when the local Parquet checksum and bucket match. The AWS replay rechecks the raw S3 object's size and recorded SHA-256 metadata and the curated object's size.
2. **Reconcile and rank.** The replay requires more than one billion actual compressed input bytes and a complete manifest for every expected hour. Athena registers the event-date partitions and compares each day's input rows with the corresponding manifest totals before running the ranking query. February 1–7 is the baseline and February 8 is the target. Record the actual Athena result and reported query scan bytes. Keep billing estimates distinct from observed scan volume. Preserve the evidence under `data/evidence/`, with the summarized result and provenance in `data/historical.json`. Internal SQL, query identifiers, and refresh diagnostics stay out of the public API.
3. **Publish.** The publisher writes immutable board rows, verifies each partition's count, saves version metadata, and conditionally advances `pk=control, sk=active`. Only a verified publisher with a matching prior version can advance the pointer. A published page can continue to read its older version while that version remains available. Local publication also retains versioned JSON files under `data/versions/`.
4. **Check both views.** Verify `ready: true`, a common active version across the status and first board pages, a dated Historical view with results, and the expected Discovery topics. A newly tracked repository has a null Discovery score until it has two qualifying observations at least seven days apart.

### Initial release recovery

On December 14 at 21:14:31 UTC the newer collection was incomplete. Its emerging developer-tools search reported 15,597 matches and produced zero usable search results. The refresh recorded 49 direct lookups with no recorded errors. The publisher's completeness gate held the release and the failed snapshot remains available for diagnosis.

An authorized operator preserved the failed snapshot, staged an unchanged copy of the complete 20:57:34 UTC Discovery snapshot with the completed Athena replay, and released the publication hold for the isolated initial-release invocation. At 21:27:59 UTC the normal publisher verified the inputs and board counts and conditionally advanced the pointer. The audit `evidence/manual-recovery.json` records the selected snapshot time and SHA-256, the preserved incomplete snapshot's SHA-256, the original Athena replay file's SHA-256, the active version, and board counts. The public status and both board modes matched the active version afterward. Future daily runs continue to require the latest complete collection.

For a similar authorized recovery, retain the failed snapshot, use a separate staging directory with only the selected verified snapshot in `snapshots/` and the verified replay in `historical.json`, and verify the digests before invoking `python -m radar.cli --data <staging-directory> publish --table "$RADAR_TABLE"`. Record the stage inputs and output version. Verify the DynamoDB pointer and both public boards before resuming the daily publisher. Use this procedure for an explicit, reviewed release decision.

## Optional Recent stars release

The one-time aggregate collector uses a complete Discovery snapshot to select up to 40 repositories across the four corroborated topics. It checks the anonymous core request budget, reserves five calls and requests one page of three weeks per selected repository. The last eligible common provider week ends at least 24 hours before collection starts. A repository must already exist at the start of that week. A missing week, quota denial or incomplete exposure yields an unscored record. A successful zero count remains zero. In the December 14 collection, 39 of 40 sampled repositories could be scored from the 120-repository cohort. Twelve had positive counts. Saved responses and coverage (`star-history-demo.json` in the separately submitted course evidence archive) · [GitHub aggregate endpoint](https://docs.github.com/en/rest/activity/starring#get-repository-star-history)

To verify the existing collection without another GitHub request, place the original, byte-for-byte snapshot in the staging directory's `snapshots/` folder under its timestamp filename. Stage the approved historical replay beside that folder. The publication command verifies the snapshot digest, identities, topic assignments, provider week, per-day totals and sample coverage. Supply the saved aggregate file to the normal release.

```sh
python -m radar.cli --data "$stage" publish --table "$RADAR_TABLE" \
  --star-history evidence/star-history-demo.json
```

For a new authorized collection, set `snapshot` to the complete timestamped Discovery file and `evidence_path` to an unused output path. The collector uses public API data without a token. A sample size of 10 consumes at most ten per-repository requests in addition to the quota check. Review the output coverage before publishing it against the same snapshot.

```sh
python -m radar.star_history "$snapshot" "$evidence_path" --limit 10
```

For the simple offline preview, follow the root README. To reconstruct a publication instead, first extract the course Evidence.zip, then use the saved evidence and the same publication command with `RADAR_TABLE` unset and `--table "$RADAR_TABLE"` omitted. Confirm the release through `/api/status` and `/api/boards?mode=weekly&topic=all`. The site opens Recent stars when the active version includes that mode. The normal daily job republishes Discovery and Historical only. To preserve the three-mode demonstration, radar-daily.timer was disabled and confirmed inactive at 23:01 UTC on December 14. The published snapshot stays dated; the disabled timer will not run tomorrow morning. Web serving, certificate renewal and the budget stop remain active. See ../evidence/demo-refresh-paused.json. Resuming the ordinary publisher without --star-history would remove the one-time weekly view.

## Daily refresh, troubleshooting, and restoration

The daily timer is currently disabled for the assessment snapshot. Inspect it with `systemctl status radar-daily.timer --no-pager`. Only after the demonstration and after deciding whether to collect a new weekly sample, resume automatic updates with the following commands. An ordinary update will publish Discovery and Historical only; it does not retain the dated one-time weekly input.

```sh
sudo systemctl enable --now radar-daily.timer
systemctl list-timers radar-daily.timer
sudo systemctl status radar-daily.service --no-pager
sudo tail -n 50 /var/log/radar/jobs.log
```

The timer schedules the collection for 14:00 UTC with up to two minutes of jitter. Before the demonstration pause, its next scheduled run was December 15 at 14:01:31 UTC. That run is cancelled by the disabled timer. Collection runs only while EC2 is available. If the host misses a scheduled run, the persistent timer can collect a new observation when the host returns. The job uses a host-local lock and republishes the existing Athena replay with a complete Discovery snapshot. The host setup forwards logs to `/radar/web` and `/radar/jobs` with seven-day retention. `infra/monitor.py` configures an API error metric filter and job failure alarm. The saved alarm history records transitions to ALARM at 20:30:03 UTC and OK at 20:32:03 UTC during a synthetic exercise.

- **Data pending or unhealthy.** Separate web process health from index readiness. If ingestion stops, inspect the first failed or missing manifest and log. Re-run the same date range once the underlying cause is resolved. If Athena coverage differs from the manifests, reconcile S3 partitions and objects before retrying. A failed pipeline does not justify advancing the pointer.
- **GitHub throttling or an incomplete snapshot.** Preserve the last good board, inspect the job logs and local diagnostic snapshot, and retry after rate limits allow. A later complete run is a new observation.
- **Temporary CPU credits during the initial backfill.** The project instance entered Unlimited at 20:39:53 UTC on December 14 after its earned balance approached zero. The persistent reset was armed for 22:39:49 UTC. At approximately 21:13 UTC an EC2 API read verified Standard after the earlier manual reset. Review EC2 credit metrics and any charge when closing out the lab. The one-time reserve and Standard-mode comparison are in the [cost analysis](COST_ANALYSIS.md).
- **Compute stop timer.** `radar-budget-stop.timer` is enabled for December 15 at 20:01:39 UTC, 24 hours after launch. EC2 verifies that instance-initiated shutdown stops the host. The timer requires systemd to be running at the deadline and will not catch up after a missed firing. Learner Lab may stop the host sooner. The estimate budgets 24 total VM hours, while storage and the retained Elastic IP can accrue charges throughout the seven-day window. Confirm the EC2 state and handle retention and cleanup separately.
- **Restore availability.** The recorded exercise tested a simulated publication hold and an incomplete snapshot. Both preserved the active pointer. The planned same-host web restart replaced the process and returned healthy loopback status, both boards and the same version in 0.932 seconds. To repeat it during an approved maintenance window, use `infra/verify-recovery.py` and capture its output. If the host was stopped, start only the tagged project instance and verify the timer, both endpoints, and the TLS certificate. For a manual index rollback, verify the earlier board rows and version metadata and coordinate with the daily publisher.
- **End the lab or clean up.** Capture the project evidence and check retention needs. In the console, verify ownership by checking the project tag and deployment records before changing any resource. Close only project ingress and stop only the project instance when appropriate. Separately review and approve any release of its Elastic IP or deletion of its volume, bucket data, table, workgroup, catalog entries, logs, or alarm. The deployment has no bulk teardown command. Preserve other lab instances, the default VPC, and shared course resources. Stopped instances can still incur storage and Elastic IP charges. [EC2 stop/start behavior and costs](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/how-ec2-instance-stop-start-works.html), [dated cost inputs and scenarios](cost-sources.json).

## Public HTTPS setup and verification

Obtain explicit approval for public inbound TCP 80 and 443, the retained IPv4 address, and acceptance of the certificate subscriber agreement. `infra/enable-public.py --approved` uses the private deployment state to allocate and attach a project Elastic IP and open those two ports. Then `infra/setup-tls.py <public-ip> --approved` runs as root on the project host and configures Nginx and the Let's Encrypt short-lived IP certificate. Before certificate issuance, the HTTP listener serves only ACME proofs. Afterward, it redirects application traffic to HTTPS. The proxy allows GET/HEAD, applies a rate limit, and forwards requests to the loopback application. Port 22 and the application listener remain closed to inbound public traffic.

After publication, `infra/verify-public.py` verified TLS 1.3, the site and assets, the health and status endpoints, both populated board modes, versioned pagination, the HTTP redirect, and method and parameter rejection. The short test from one client location used 10 concurrent clients, 60 HTTPS requests with TLS startup included, and zero errors. It measured 106.21 ms p50 and 236.41 ms p95. An SSM check separately verified the renewal timer and a successful certificate renewal dry run with deploy hooks. The renewal timer checks every six hours while the host is running. The certificate lifetime is 160 hours, so recheck validity after a lab shutdown. [Let's Encrypt IP certificates](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability).

## Demo runbook · 5–8 minutes

Prepare the web endpoint, the project AWS console tabs, and an authorized private view of logs or evidence before recording. Use the trusted public HTTPS URL after approval and external verification. Otherwise use the private Session Manager tunnel and describe its access scope. Display actual measured outputs and label an unfinished stage as pending.

| Time | Show | What to verify |
| --- | --- | --- |
| 0:00–1:15 | Published board modes | If Recent stars is present, show its week, sample coverage and observed retained count. In Discovery show the seven-day net baseline. In Historical show the February 8 WatchEvent ratio. Pick a topic and paginate. |
| 1:15–2:15 | S3 raw, curated, and manifest prefixes | Show the completed hourly manifest count and the measured compressed raw bytes. An authorized shell can run `aws s3 ls "s3://$RADAR_BUCKET/raw/gharchive/" --recursive --summarize`. Highlight the size and checksum fields in a manifest. |
| 2:15–3:30 | Athena workgroup and successful coverage query | Display the daily counts for all event types, their reconciliation to manifest totals, and the replay run's bytes scanned. Open existing evidence where available to avoid paying to repeat the full query. |
| 3:30–4:30 | DynamoDB active pointer and board version | Inspect `pk=control, sk=active` and a `v#VERSION#t#all#m#historical` partition. Confirm the API reports the same active version. |
| 4:30–5:30 | Security and operations | Show the S3 public access block, the project security group's actual inbound rules, the local application binding, and the daily timer or job log. Explain the shared Learner Lab role. |
| 5:30–7:00 | Failure handling and restoration | Show a recorded restart or, during an approved window, restart the web service and verify both health and the previous active board version. Explain how a missing archive or incomplete snapshot protects the last good publication. |

The Athena coverage query used in the demo can be reproduced in workgroup `radar`.

```sql
SELECT event_date, COUNT(*) AS rows_read
FROM radar.events
WHERE event_date BETWEEN '2023-02-01' AND '2023-02-08'
GROUP BY event_date
ORDER BY event_date
```

Keep account and instance identifiers, internal commands and query identifiers, credentials, and private bucket names out of public screenshots. Use the [cost model and primary pricing evidence](cost-sources.json) for estimated scenarios. The cost model is distinct from metered charges.

### Reproduction walkthrough

Use this walkthrough to inspect the deployment and reproduce its validation. Record the time, checks and observed outputs for any new run.

1. From your own browser, open the public endpoint. Inspect the certificate, use one Discovery topic, and select Historical to verify the observed date. Check `/health` and `/api/status`. If the index is still pending, record the returned readiness state.
2. In your Learner Lab AWS console, confirm the project's EC2 instance and security group, then open its S3 raw, curated and manifest prefixes. Compare the recorded archive count and raw bytes with the input evidence. If the Athena replay is available, open the existing coverage query result and reconcile the eight daily counts to the manifests.
3. When the index is published, inspect the current DynamoDB active pointer and compare its version with the API response. Confirm both boards have rows. Capture the smallest useful evidence with private identifiers redacted for presentation.
4. To reproduce the local workflow, follow the repository quickstart with a disposable directory. Pass `--data <directory>` to the discovery and publication commands and set `RADAR_INDEX_PATH=<directory>/index.json` for the local web service. Record the commands and observed results. A formal relevance check requires reviewing the top ten placements per topic against their stated capabilities and recording the judgments, including ambiguous cases.
