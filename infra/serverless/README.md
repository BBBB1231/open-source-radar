# Radar serverless demo

The Lambda adapter serves the existing website and reads the active DynamoDB index through the existing Radar API. It accepts GET and HEAD, leaves CORS unconfigured, and carries the security headers from the Nginx HTTPS deployment. The frontend, static assets, API, and health endpoint share one HTTPS origin.

## Build locally

From the repository root, run `python3 infra/serverless/build.py` with `uv` available. The builder installs pinned serving dependencies as Linux x86_64 wheels for Python 3.12 and writes `../.final-build/serverless/radar-lambda.zip`. The ZIP contains the serving application and static assets. Ingestion tools and event data live in the existing project and AWS storage.

The package uses the project environment's dependency versions and Mangum 0.22.0. The build checks for the expected Pydantic Linux extension and verifies ZIP integrity and size.

## AWS settings

- Use a ZIP-based Lambda on Python 3.12, x86_64, with handler `radar_lambda.handler`.
- Set `RADAR_TABLE` to the existing active index. Deploy the function in the table's region. The Lambda runtime supplies `AWS_REGION`.
- Use an approved Lambda execution role that permits `dynamodb:GetItem` and `dynamodb:Query` on the table, plus CloudWatch Logs access. The Lambda role needs no VPC attachments.
- Use API Gateway HTTP API, Lambda proxy integration payload format 2.0, and the auto-deployed `$default` stage. Set the `$default` route to this integration so `/`, `/static/*`, `/api/*`, and `/health` use the same HTTPS origin. Leave API Gateway CORS unconfigured.
- The deployed small-demo configuration uses 512 MB, a 10-second timeout, reserved concurrency of 2, and an API Gateway throttle of 2 requests per second with a burst of 10. These values were read back from AWS after deployment.
- Set `RADAR_DEMO_EXPIRES_AT` to the UTC timestamp for the planned end of the demo, with syntax `YYYY-MM-DDTHH:MM:SSZ`. On and after that deadline permitted methods return HTTP 410 before the app or DynamoDB is accessed.
- Delete the public API and Lambda after the demo. Gateway traffic, Lambda invocations that return HTTP 410, retained logs, and DynamoDB storage can still incur charges until the relevant resources are removed. Throttling and the deadline do not enforce a dollar cap.

Check root and static assets over HTTPS, confirm `/api/status` reports the expected version from DynamoDB, and request `/api/boards` for discovery, historical, and weekly. Follow a pagination cursor and verify invalid input and write methods are rejected. After the Learner Lab session ends, verify the public origin again from outside the AWS console. The Lambda reads the existing publication even when the EC2 ingestion host is stopped.

## Deployed assessment demo

The public demo was deployed on December 14, 2026, at 7:31 p.m. New York time. The deployment receipt verified an active Python 3.12 Lambda with 512 MB of memory, a 10-second timeout, reserved concurrency of 2, and HTTP API throttling at 2 requests per second with a burst of 10. The function uses the existing Learner Lab role and DynamoDB table. [Open the Radar demo](https://r5b33dr0t9.execute-api.us-east-1.amazonaws.com/?mode=weekly)

The public acceptance run finished at 7:32 p.m. New York time. It verified TLS 1.3, the homepage and assets, GET and HEAD, security headers, POST rejection with HTTP 405, and the ready DynamoDB version `f0e1a197da14499481dc4da2f7c879f3`. Across 35 serial requests it matched all 1,379 public rows in 11 boards against the saved verification evidence, including values and order across pagination.

The configured deadline is December 28, 2026 at 11:59:59 p.m. New York time (`2026-12-29T04:59:59Z`). The demo depends on Learner Lab account and course access remaining active. The public checks ran during an active lab session. See [Demo extension](../../docs/DEMO_EXTENSION.md) for continuity, cost, and cleanup details.

## Review the deployment and run local tests

Set `RADAR_AWS_ACCOUNT_ID` explicitly to the authorized target account. From the repository root, the deploy script prints its account-scoped deployment plan by default. Keep the deployment receipt when resuming a partially completed deployment. An authorized operator can use the explicit apply option. The script runs a private Lambda preflight before it creates a public endpoint.

```sh
export RADAR_AWS_ACCOUNT_ID="<your-12-digit-account-id>"
.venv/bin/python infra/serverless/deploy.py \
  --bundle ../.final-build/serverless/radar-lambda.zip
uv pip install --python .venv/bin/python mangum==0.22.0
.venv/bin/python -m pytest -q tests/test_serverless.py tests/test_web.py
```

The handler tests use local fixtures and API Gateway payload 2.0 request envelopes. They skip when the optional Mangum adapter is absent.
