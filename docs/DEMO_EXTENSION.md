# Assessment demo extension

Use the serverless URL for the extended assessment window. It serves the same site and presents the verified December 14 DynamoDB publication, version `f0e1a197da14499481dc4da2f7c879f3`. [Open the new Radar demo](https://r5b33dr0t9.execute-api.us-east-1.amazonaws.com/?mode=weekly)

The original submission URL points to the EC2 host. That host handled the batch ingestion and remains subject to Learner Lab's EC2 session and stop schedule. The new URL goes through API Gateway and Lambda to the existing DynamoDB table independently of that host. The assessment demo serves a frozen publication. The batch refresh is paused. [Original EC2 submission URL](https://184.197.31.4/?mode=weekly)

The demo is configured to serve until December 28, 2026 at 11:59:59 p.m. New York time (`2026-12-29T04:59:59Z`), subject to the course and Learner Lab account remaining active. From that timestamp, the handler returns HTTP 410 for GET and HEAD. The public acceptance check ran during an active lab session. It verified public HTTPS with TLS 1.3 and confirmed readiness and all 1,379 published rows across 11 boards in 35 rate-limited requests. Rows matched the saved source evidence in order and public field values across pagination.

The 14-day cost model estimated **$5.34** in additional charges under its planning assumptions, including 100,000 requests and retained resources. The planning target was **$8**. Actual charges vary with traffic, resource retention, and other coursework, and the Learner Lab budget display can lag. The HTTP deadline and throttling reduce exposure, while retained resources and requests can still incur charges.

After the window, an authorized operator can delete the assessment HTTP API `r5b33dr0t9` first, then the Lambda function `open-source-radar-demo`. Its log group `/aws/lambda/open-source-radar-demo` has seven-day event retention. Preserve any required evidence before removing the group. Review the separately retained EC2 volumes, Elastic IP, S3 lake, and DynamoDB table before any cleanup of those resources, since they support the original submission and its evidence. [Deployment details](../infra/serverless/README.md)
