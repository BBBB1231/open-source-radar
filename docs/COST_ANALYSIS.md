# Open-Source Radar cost analysis

Public USD on-demand rates checked December 14, 2026. The comparison uses AWS Northern Virginia (`us-east-1`) and Google Cloud South Carolina (`us-east1`). The [cost model](cost-sources.json) records rates, sources, usage assumptions, and the calculation for each line.

## Four-week and extended operating estimates

The focused project runs one Linux VM for 160 hours over four weeks and budgets one month of storage. The extended case runs one VM for 730 hours per month and models 100 daily users. Both keep a 30 GiB boot disk and use same-region Parquet for SQL queries. All amounts in the table are USD before standing free usage allowances.

| Cost item | Focused / extended quantity | Focused AWS | Focused Google Cloud | Extended AWS per month | Extended Google Cloud per month |
| --- | --- | ---: | ---: | ---: | ---: |
| EC2 `t3.medium` / Compute Engine `e2-medium` | 160 / 730 VM hours | $6.69 | $5.36 | $30.51 | $24.46 |
| EBS gp3 / zonal balanced Persistent Disk | 30 / 30 provisioned GiB-month | $2.40 | $3.00 | $2.40 | $3.00 |
| S3 Standard / regional Standard Cloud Storage | 20 / 100 GiB-month | $0.46 | $0.40 | $2.30 | $2.00 |
| Object write and list requests | 1,000 / 10,000 requests | $0.01 | $0.01 | $0.05 | $0.05 |
| Object read requests | 10,000 / 100,000 requests | <$0.01 | <$0.01 | $0.04 | $0.04 |
| Athena / BigQuery on-demand SQL | 100 GiB / 1 TiB billed scan | $0.49 | $0.61 | $5.00 | $6.25 |
| DynamoDB / Firestore point reads | 100,000 / 1,000,000 reads | $0.01 | $0.06 | $0.13 | $0.60 |
| DynamoDB / Firestore document or item writes | 10,000 / 100,000 writes | $0.01 | $0.02 | $0.06 | $0.18 |
| DynamoDB / Firestore storage | 0.1 / 1 GiB-month | $0.03 | $0.02 | $0.25 | $0.18 |
| Public IPv4 | 160 / 730 address-hours | $0.80 | $0.80 | $3.65 | $3.65 |
| VM internet egress to North America | 1 / 10 GiB | $0.09 | $0.12 | $0.90 | $1.20 |
| CloudWatch Logs / Cloud Logging ingestion | 0.1 / 1 GiB | $0.05 | $0.05 | $0.50 | $0.50 |
| Log storage for 30 days | Up to 0.1 / 1 GiB-month | <$0.01 | Included | $0.03 | Included |
| Custom monitoring metrics | Four series during 160 / 730 emission hours | $0.26 | $0.08 | $1.20 | $0.34 |
| Standard metric alarm / alert policy | One active for the billing month | $0.10 | $0.00 | $0.10 | $0.00 |
| Monitoring metric write API | 100 / 100 modeled requests | <$0.01 | $0.00 | <$0.01 | $0.00 |
| **Total** | | **$11.40** | **$10.52** | **$47.12** | **$42.45** |

The constant 100-daily-user reference projection applies the same monthly demand to 12 and 36 months. Costs use on-demand rates without promotional credits, tax, or contracted discounts. Totals use unrounded line items, so displayed rows may differ from the totals by a cent. The second pair of columns assumes the documented standing free usage is available to this project.

| Period | AWS before allowances | Google Cloud before allowances | AWS after allowances | Google Cloud after allowances |
| --- | ---: | ---: | ---: | ---: |
| Focused four weeks | $11.40 | $10.52 | $10.86 | $9.46 |
| Extended one month | $47.12 | $42.45 | $44.14 | $34.13 |
| Extended one year | $565.47 | $509.45 | $529.70 | $409.61 |
| Extended three years | $1,696.41 | $1,528.35 | $1,589.09 | $1,228.83 |

- **Compute.** Both VMs advertise 2 vCPUs and 4 GiB RAM. T3 earns CPU credits at a 20% baseline per vCPU and uses Standard credit mode in the model. The E2 shared-core VM sustains 50% of each vCPU and supports short bursts. AWS lists $0.0418/hour on the regional T3 product table and $0.0416/hour in Prescriptive Guidance. The estimates use $0.0418 and the JSON records the alternative. Google Cloud's regional E2 rate is $0.03350571/hour. [AWS T3 product pricing](https://aws.amazon.com/ec2/instance-types/t3/) · [AWS Prescriptive Guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/optimize-costs-microsoft-workloads/right-size-selection.html) · [Google Cloud VM pricing](https://cloud.google.com/products/compute/pricing/general-purpose?hl=en) · [E2 shared-core behavior](https://docs.cloud.google.com/compute/docs/general-purpose-machines#e2_shared-core_machine_types)
- **Storage and SQL.** EBS gp3 and zonal balanced Persistent Disk cost $0.08 and $0.10 per GiB-month. S3 Standard and regional Standard Cloud Storage cost $0.023 and $0.020 per GiB-month. Athena scans S3 at $5 per TiB. BigQuery reads a same-region Cloud Storage external table at $6.25 per TiB after its first 1 TiB/month allowance. The model stores one copy of the Parquet data and applies each engine's billed-scan units. [Amazon EBS pricing](https://aws.amazon.com/ebs/pricing/) · [Persistent Disk pricing](https://cloud.google.com/compute/disks-image-pricing?hl=en) · [S3 pricing](https://aws.amazon.com/s3/pricing/) · [Cloud Storage regional pricing example](https://cloud.google.com/storage/pricing-examples) · [Athena pricing](https://aws.amazon.com/athena/pricing/) · [BigQuery pricing](https://cloud.google.com/bigquery/pricing?hl=en) · [BigQuery external tables](https://docs.cloud.google.com/bigquery/docs/external-data-cloud-storage)
- **Metadata database.** Small strongly consistent DynamoDB reads and nontransactional writes use one request unit each. Firestore bills reads and writes by document. The South Carolina Standard rates are $0.06 per 100,000 reads and $0.18 per 100,000 writes. Larger items, transaction and index work, backups, and replication can change the comparison. [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/) · [DynamoDB request unit rules](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/read-write-operations.html) · [Firestore regional pricing](https://cloud.google.com/firestore/pricing?hl=en)
- **Network.** Both providers use $0.005 per public address-hour at these rates. The base comparison charges internet egress at the first paid band, $0.09/GiB for EC2 and $0.12/GiB for Google Cloud Premium Tier to North America. [AWS VPC public IPv4 pricing](https://aws.amazon.com/vpc/pricing/) · [EC2 transfer pricing](https://aws.amazon.com/ec2/pricing/on-demand/) · [Google Cloud VPC pricing](https://cloud.google.com/vpc/pricing)
- **Monitoring.** Radar publishes `CollectionSuccess`, `JobDuration`, and `JobFailure` through the SDK and derives `APIError` from logs. One 60-second CloudWatch alarm evaluates `JobFailure`. AWS prices the custom metrics at $0.30 per metric-month during hours with publication and the alarm at $0.10 per alarm-metric-month while it exists. The equivalent Google Cloud design models four scalar series, one sample per minute per series, at eight bytes per sample and $0.258/MiB before its 150 MiB allowance. An equivalent Google alert policy has no charge at the currently effective rate. Google announced alert-policy pricing no sooner than September 1, 2027. If activated, one reference with one point returned every 30 seconds would add about $0.39 per modeled month. [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/) · [CloudWatch billing and hourly proration](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch_billing.html) · [Google Cloud Observability pricing](https://cloud.google.com/products/observability/pricing)

## Growth to 1,000 daily users

The scaled design places one web VM in each of two zones behind a managed HTTPS load balancer. A third VM runs the daily batch for two hours, keeping collection work off the serving tier. AWS uses an Application Load Balancer with two EC2 targets. Google uses a global external Application Load Balancer with two Compute Engine backends in South Carolina. Each design keeps three 30 GiB boot disks and one regional database. The forecast assumes 730 hours for each always-on web VM and 60 batch hours. Workload capacity and zone failover have yet to be tested.

At **1,000 daily users × 50 board requests × 30 days**, the service returns 1.5 million pages and 30 million visible rows per month. A 50 KiB response produces 71.53 GiB of internet egress. Each request adds 1 KiB in the opposite direction. For both designs, a page reads one version pointer plus 20 displayed rows and one lookahead row. With 1 KiB items and a pointer of at most 4 KiB, DynamoDB consumes seven strongly consistent read units per page. Firestore bills 22 document reads. This yields 10.5 million AWS read units and 33 million Google document reads per month. A daily publisher also writes 100,000 items per month. The Google forecast assumes the board lookup qualifies for the single-range-field exemption from index-entry read charges. [DynamoDB read rounding](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/read-write-operations.html) · [Firestore read pricing](https://cloud.google.com/firestore/pricing)

| Monthly cost at 1,000 daily users | Month 1 basis | AWS | Google Cloud |
| --- | --- | ---: | ---: |
| Web and batch compute | 1,520 VM-hours | $63.54 | $50.93 |
| Boot disks | 90 GiB-month | $7.20 | $9.00 |
| Archive storage and object requests | 110 GiB-month, 12,000 writes/lists, 120,000 reads | $2.64 | $2.31 |
| Analytical queries | 2 TiB billed scan over rolling date partitions | $10.00 | $12.50 |
| Database operations | 10.5M read units or 33M document reads, plus 100,000 writes | $1.38 | $19.98 |
| Database storage | 1.0625 GiB-month | $0.27 | $0.19 |
| Public IPv4 | 2,980 AWS / 1,520 Google address-hours | $14.90 | $7.60 |
| Load balancer and processing | 730 hours, request and response traffic | $17.05 | $18.83 |
| Internet egress | 71.53 GiB to North America | $6.44 | $8.58 |
| Logs, metrics and alarm | 2 GiB logs, 30-day retention, four series, one alarm | $2.37 | $1.34 |
| **Month 1 before allowances** | | **$125.77** | **$131.27** |

Every VM uses a public address for outbound service calls while running. Web ingress would admit only the managed frontend and its health probes. The AWS forecast adds two ALB addresses at $0.005 per hour each. Its ALB costs $0.0225 per hour plus $0.008 per LCU-hour. At steady traffic, with at most one short connection per request, ordinary TLS and fewer than ten routing rules, processed bytes determine the estimate of 78.336 LCU-hours per month. Connection bursts and larger TLS keys can raise charges. Google charges $0.025 per hour for the first forwarding-rule group and $0.008/GiB in each direction. Its attached forwarding-rule address has no separate address charge. Both designs pay internet egress in addition to load-balancer processing. [AWS Elastic Load Balancing pricing](https://aws.amazon.com/elasticloadbalancing/pricing/) · [AWS VPC IPv4 pricing](https://aws.amazon.com/vpc/pricing/) · [Google Cloud load-balancing pricing](https://cloud.google.com/vpc/network-pricing) · [Google Cloud external IP pricing](https://cloud.google.com/vpc/pricing)

Archive storage opens at 100 GiB and retains 20 additional GiB each month. Database storage opens at 1 GiB and grows by 0.125 GiB per month, including estimated storage overhead. Uniform arrivals make the month-1 archive average 110 GiB. Month-end archive holdings reach 340 GiB after one year and 820 GiB after three. Summing monthly averages gives 2,640 and 16,560 GiB-months respectively. Date-pruned queries keep scanning the same recent window as the archive grows. Every period uses current on-demand rates and the monthly totals before rounding.

| Forecast horizon | AWS | Google Cloud |
| --- | ---: | ---: |
| Month 1 | $125.77 | $131.27 |
| Month 12 | $131.18 | $135.92 |
| **First 12 months combined** | **$1,541.71** | **$1,603.12** |
| Month 36 | $142.97 | $146.06 |
| **First 36 months combined** | **$4,837.34** | **$4,991.88** |

Google's lower VM cost leads in the 100-user reference case. At 1,000 users the per-document read charge makes its total higher for the specified page shape. Altering page size, adding a shared cache, or consolidating result rows into documents changes that result. Both larger designs still depend on one region, one batch worker and the upstream APIs. Estimates exclude domain registration, CDN, WAF, dedicated NAT and disaster-recovery copies. Additional projects sharing an account may consume the available free allowances.

## Seven-day AWS execution budget

The **$10 execution authorization** is for the seven-day AWS operating plan. The four-week 160-hour comparison exceeds that authorization and serves as a separate classroom projection. The shorter plan budgets 24 running VM hours, a 30 GiB disk and up to 20 GiB of S3 Standard objects retained for seven days, and up to 1 GiB of ingested logs with the deployment's seven-day retention. It budgets 168 hours for the alarm and conservatively allows all four custom metrics to publish in all 168 hours.

| Budget item | Earlier plan without an Elastic IP | Approved and selected Elastic IP plan |
| --- | ---: | ---: |
| Running EC2 hours | 24 | 24 |
| Billable public IPv4 hours | 24 | 168 |
| Public IPv4 at $0.005/hour | $0.12 | $0.84 |
| Gross execution estimate before CPU reserve | **$3.21** | **$3.93** |
| Estimate after documented standing allowances | $2.31 | $3.03 |
| Modeled headroom under $10 before allowances and CPU reserve | $6.79 | $6.07 |
| Temporary Unlimited-mode CPU reserve | — | $0.20 |
| **Gross estimate with CPU reserve** | — | **$4.13** |
| **Modeled headroom under $10 with CPU reserve** | — | **$5.87** |

The December 14 deployment used an associated Elastic IP. The final public check completed with normal TLS verification. The $3.93 fixed-IP base assumes the address is retained for seven days. AWS charges the same hourly rate while the address is attached or idle, so 144 additional address-hours add **$0.72**. Charges continue until the address is released. The seven-day period is a planning assumption and does not schedule release. [AWS VPC public IPv4 pricing](https://aws.amazon.com/vpc/pricing/) · [EBS proration](https://aws.amazon.com/ebs/pricing/) · [S3 retention and storage pricing](https://aws.amazon.com/s3/pricing/) · [CloudWatch Logs retention](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/Working-with-log-groups-and-streams.html)

During historical ETL, CloudWatch showed 20.0% CPU utilization and a CPU credit balance near zero while the `t3.medium` ran in Standard mode. Temporary Unlimited mode was verified active at 20:39:53 UTC on December 14, 2026. The operator invoked the reset early. A separate EC2 read confirmed Standard mode at approximately 21:13 UTC, and the scheduled fallback reset was disabled. With both vCPUs saturated, the 0.4 vCPU baseline leaves 1.6 surplus vCPUs. At $0.05 per surplus vCPU-hour for Linux, two hours model **$0.16** in surplus charges. The **$0.20** reserve includes $0.04 for timing variation. This use fits within the existing modeled 24 VM hours, and the address remains budgeted for 168 hours. The reserve is a budget estimate. Actual charges depend on metered CPU credits and timing, and a budget entry cannot enforce spending. The four-week and extended comparisons still use Standard mode. [AWS EC2 On-Demand and Unlimited pricing](https://aws.amazon.com/ec2/pricing/on-demand/) · [AWS Unlimited mode billing](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/burstable-performance-instances-unlimited-mode.html)

The seven-day budget allocates 100 GiB to billed SQL scans, and the workgroup enforces a separate 2,000,000,000-byte cutoff per query. The February 1–8 replay measured **17,399,028,040 compressed raw bytes (17.40 GB)** across 192 hourly inputs and **655,699,508 Parquet bytes**. The ranking query reported **649,197,978 scanned bytes**. Pricing the entire archive as scanned bytes for every query would overstate this query's measured usage. Historical run measurements (see `final-acceptance.json` in the submitted Evidence.zip) · [Athena workgroup cutoff](https://docs.aws.amazon.com/athena/latest/ug/workgroups-control-limits.html)

Account-level Learner Lab and AWS billing captures are provided in the private course submission. Their scopes and reporting windows differ, and they include other coursework. Project-only billed charges remain unknown. The $4.13 execution figure remains a forecast.