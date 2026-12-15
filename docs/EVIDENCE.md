# Course evidence guide

The AWS console screenshots, deployment receipts, report, slides and recorded demonstration are delivered separately through the course submission. They are not uploaded to this public repository. This guide helps the professor locate the evidence in **Open-Source_Radar_Evidence.zip**.

## Historical processing

| File or screenshot | Attributes to observe |
| --- | --- |
| `s3-eight-day-partitions.png` | Eight date prefixes, February 1–8, 2023; use processing receipts as well as storage coverage |
| `athena-eight-day-results.png` | Completed query, eight dates and reconciled curated daily counts |
| `manifest-summary.json` | 192 hourly inputs, compressed bytes, curated counts and validation totals |
| `historical-verified.json` | Historical ranking and query provenance |

## Cloud implementation and serving

| Screenshot | Attributes to observe |
| --- | --- |
| `dynamodb-published-rows.png` | Versioned partition key and rank sort key |
| `ec2-security-rules.png` | Original host ingress on 80/443; no port 22 |
| `serverless-lambda-config.png` | API Gateway trigger, 512 MB memory and 10-second timeout |
| `serverless-lambda-concurrency.png` | Reserved concurrency 2 |
| `serverless-api-stage.png` | Default stage, invoke URL and automatic deployment |
| `serverless-api-throttle.png` | Default-route rate 2 requests/second and burst 10 |

## Dated receipts

- `weekly-deployment.json`: original EC2 weekly release and 53 passing tests.
- `demo-refresh-paused.json`: disabled collection timer preserving the assessment snapshot.
- `public-weekly-acceptance.json`: source hashes for the advanced comparison script.
- `serverless-public-check.json`: December 14 public endpoint acceptance, including trusted TLS and 1,379 placements in 11 boards.

The [local preview](../README.md#run-the-preserved-demo-locally) uses only saved responses from the public application API. It remains usable after the live endpoint expires. It demonstrates application behavior; it does not replace the AWS implementation evidence submitted through the course.
