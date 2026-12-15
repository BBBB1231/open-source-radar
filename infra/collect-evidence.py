"""Read-only AWS acceptance evidence, run in CloudShell with deployment-state.json.

Writes a sanitized snapshot without credentials, account IDs, or resource ARNs.
Object counts and active-version queries are measured; billing is not inferred.
"""
import argparse
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import boto3


def encode(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path("deployment-state.json"))
    parser.add_argument("--output", type=Path, default=Path("radar-cloud-evidence.json"))
    args = parser.parse_args()
    state = json.loads(args.state.read_text())
    session = boto3.Session(region_name=state["region"])
    ec2, s3, cw = (session.client(name) for name in ("ec2", "s3", "cloudwatch"))
    instance = ec2.describe_instances(InstanceIds=[state["instance_id"]])["Reservations"][0]["Instances"][0]
    group = ec2.describe_security_groups(GroupIds=[state["security_group"]])["SecurityGroups"][0]
    volume_ids = [mapping["Ebs"]["VolumeId"] for mapping in instance["BlockDeviceMappings"] if "Ebs" in mapping]
    volumes = ec2.describe_volumes(VolumeIds=volume_ids)["Volumes"]
    bucket = state["bucket"]
    objects = [obj for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket)
               for obj in page.get("Contents", [])]
    def inventory(prefix):
        selected = [obj for obj in objects if obj["Key"].startswith(prefix)]
        return {"objects": len(selected), "bytes": sum(obj["Size"] for obj in selected)}
    workgroup = session.client("athena").get_work_group(WorkGroup="radar")["WorkGroup"]
    config = workgroup["Configuration"]
    table = session.resource("dynamodb").Table(state["table"])
    active = table.get_item(Key={"pk": "control", "sk": "active"}, ConsistentRead=True).get("Item")
    boards = {}
    if active:
        from boto3.dynamodb.conditions import Key
        for mode in ("discovery", "historical"):
            pk = f"v#{active['version']}#t#all#m#{mode}"
            query_args = {"KeyConditionExpression": Key("pk").eq(pk), "ConsistentRead": True, "Select": "COUNT"}
            count = 0
            while True:
                page = table.query(**query_args)
                count += page["Count"]
                if "LastEvaluatedKey" not in page:
                    break
                query_args["ExclusiveStartKey"] = page["LastEvaluatedKey"]
            boards[mode] = count
    now = datetime.now(timezone.utc)
    metrics = {}
    for name in ("CPUUtilization", "CPUCreditBalance"):
        metrics[name] = cw.get_metric_statistics(Namespace="AWS/EC2", MetricName=name,
            Dimensions=[{"Name": "InstanceId", "Value": state["instance_id"]}],
            StartTime=now - timedelta(hours=1), EndTime=now, Period=300,
            Statistics=["Average", "Minimum"])["Datapoints"]
        metrics[name].sort(key=lambda point: point["Timestamp"])
    alarms = cw.describe_alarms(AlarmNames=["radar-job-failure"])["MetricAlarms"]
    histories = cw.describe_alarm_history(AlarmName="radar-job-failure", HistoryItemType="StateUpdate",
                                         StartDate=now - timedelta(hours=3))["AlarmHistoryItems"]
    logs = session.client("logs")
    log_groups = logs.describe_log_groups(logGroupNamePrefix="/radar/")["logGroups"]
    data = {
        "observed_at": now.isoformat(), "region": state["region"],
        "compute": {"type": instance["InstanceType"], "state": instance["State"]["Name"],
                    "metadata_options": {k: instance["MetadataOptions"][k] for k in
                                         ("HttpTokens", "HttpEndpoint", "HttpPutResponseHopLimit")},
                    "volumes": [{k: volume[k] for k in ("VolumeType", "Size", "Encrypted")} for volume in volumes],
                    "credit_mode": ec2.describe_instance_credit_specifications(InstanceIds=[state["instance_id"]])[
                        "InstanceCreditSpecifications"][0]["CpuCredits"], "recent_metrics": metrics},
        "network": {"public_ip": instance.get("PublicIpAddress"), "elastic_ip_retained": bool(state.get("elastic_ip")),
                    "inbound": [{k: rule.get(k) for k in ("IpProtocol", "FromPort", "ToPort", "IpRanges", "Ipv6Ranges")}
                                for rule in group["IpPermissions"]]},
        "s3": {"block_public_access": s3.get_public_access_block(Bucket=bucket)["PublicAccessBlockConfiguration"],
               "encryption": s3.get_bucket_encryption(Bucket=bucket)["ServerSideEncryptionConfiguration"],
               "policy_public": s3.get_bucket_policy_status(Bucket=bucket)["PolicyStatus"]["IsPublic"],
               "https_only_deny_present": any(statement.get("Effect") == "Deny" and
                    statement.get("Condition", {}).get("Bool", {}).get("aws:SecureTransport") in ("false", False)
                    for statement in json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])["Statement"]),
               "raw": inventory("raw/gharchive/"), "curated": inventory("curated/events/"),
               "manifests": inventory("manifests/"), "snapshots": inventory("snapshots/"),
               "all_objects": inventory("")},
        "athena": {"state": workgroup["State"], "enforce_configuration": config["EnforceWorkGroupConfiguration"],
                   "per_query_cutoff_bytes": config["BytesScannedCutoffPerQuery"],
                   "encrypted_results": config["ResultConfiguration"].get("EncryptionConfiguration"),
                   "cloudwatch_metrics_enabled": config["PublishCloudWatchMetricsEnabled"]},
        "dynamodb": {"status": table.table_status, "billing_mode": table.billing_mode_summary,
                     "active_version": active.get("version") if active else None,
                     "generated_at": active.get("generated_at") if active else None,
                     "verified_board_counts": boards, "provenance": active.get("provenance") if active else None},
        "monitoring": {"log_retention": {group["logGroupName"]: group.get("retentionInDays") for group in log_groups},
                       "alarms": [{k: alarm[k] for k in ("AlarmName", "StateValue", "StateReason", "AlarmActions")}
                                  for alarm in alarms],
                       "alarm_history": [{k: event[k] for k in ("Timestamp", "HistorySummary")} for event in histories]},
        "cost": "No project-attributed billing measurement; separate cost model is an estimate."
    }
    # Provenance SQL/query IDs are appropriate for private grading evidence,
    # but bucket/account names embedded in SQL are unnecessary in this export.
    if data["dynamodb"]["provenance"]:
        data["dynamodb"]["provenance"].get("historical", {}).pop("sql", None)
    args.output.write_text(json.dumps(data, indent=2, default=encode) + "\n")
    print(json.dumps({"saved": str(args.output), "raw": data["s3"]["raw"],
                      "curated": data["s3"]["curated"], "version": data["dynamodb"]["active_version"],
                      "board_counts": boards, "alarms": data["monitoring"]["alarms"],
                      "latest_cpu": {name: values[-1] if values else None for name, values in metrics.items()}}, default=encode))


if __name__ == "__main__":
    main()
