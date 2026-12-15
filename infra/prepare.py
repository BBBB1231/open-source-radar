"""Reviewable, idempotent Learner Lab deployment. Run in authenticated CloudShell.

This program only creates resources tagged/named open-source-radar. It never
deletes existing course resources. --apply is necessary to perform mutations.
EC2 initially has NO inbound rules; public serving is a separate reviewed step.
"""
import argparse
import json
from pathlib import Path
import boto3
from botocore.exceptions import ClientError

REGION = "us-east-1"
PROJECT = "open-source-radar"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    session = boto3.Session(region_name=REGION)
    account = session.client("sts").get_caller_identity()["Account"]
    ec2, s3 = session.client("ec2"), session.client("s3")
    bucket = f"open-source-radar-{account}-{REGION}"
    vpc = next(v for v in ec2.describe_vpcs()["Vpcs"] if v["IsDefault"])
    subnets = ec2.describe_subnets(Filters=[{"Name": "vpc-id", "Values": [vpc["VpcId"]]}])["Subnets"]
    subnet = sorted((s for s in subnets if s["MapPublicIpOnLaunch"]), key=lambda s: s["AvailabilityZone"])[0]
    profile = session.client("iam").get_instance_profile(InstanceProfileName="LabInstanceProfile")["InstanceProfile"]["Arn"]
    ami = session.client("ssm").get_parameter(Name="/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64")["Parameter"]["Value"]
    plan = {"account": account, "region": REGION, "bucket": bucket, "table": PROJECT,
            "vpc": vpc["VpcId"], "subnet": subnet["SubnetId"], "ami": ami,
            "instance_type": "t3.medium", "cpu_credits": "standard", "disk_gib": 30,
            "instance_profile": profile, "inbound": [], "public_ipv4": True}
    print(json.dumps(plan, indent=2))
    # The default command is a reviewable read-only plan. Resource mutations
    # require the explicit flag and remain scoped to the project ownership tag.
    if not args.apply:
        return
    try:
        s3.head_bucket(Bucket=bucket)
        tags = s3.get_bucket_tagging(Bucket=bucket)["TagSet"]
        if {t["Key"]: t["Value"] for t in tags}.get("Project") != PROJECT:
            raise RuntimeError("Existing bucket is not owned by this project")
    except ClientError as error:
        if error.response["Error"]["Code"] not in ("404", "NoSuchBucket", "NotFound"):
            raise
        s3.create_bucket(Bucket=bucket)
    s3.put_public_access_block(Bucket=bucket, PublicAccessBlockConfiguration={
        "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True})
    s3.put_bucket_encryption(Bucket=bucket, ServerSideEncryptionConfiguration={"Rules": [
        {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]})
    s3.put_bucket_tagging(Bucket=bucket, Tagging={"TagSet": [{"Key": "Project", "Value": PROJECT}]})
    s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps({"Version": "2012-10-17", "Statement": [{
        "Sid": "DenyInsecureTransport", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
        "Resource": [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"],
        "Condition": {"Bool": {"aws:SecureTransport": "false"}}}]}))
    dynamo = session.client("dynamodb")
    try:
        existing_table = dynamo.describe_table(TableName=PROJECT)["Table"]
        tags = dynamo.list_tags_of_resource(ResourceArn=existing_table["TableArn"])["Tags"]
        if {t["Key"]: t["Value"] for t in tags}.get("Project") != PROJECT:
            raise RuntimeError("Existing table is not owned by this project")
    except dynamo.exceptions.ResourceNotFoundException:
        dynamo.create_table(TableName=PROJECT, BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"} for key in ("pk", "sk")],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            Tags=[{"Key": "Project", "Value": PROJECT}])
        dynamo.get_waiter("table_exists").wait(TableName=PROJECT)
    athena = session.client("athena")
    configuration = {"ResultConfiguration": {"OutputLocation": f"s3://{bucket}/query-results/",
                      "EncryptionConfiguration": {"EncryptionOption": "SSE_S3"}},
                     "EnforceWorkGroupConfiguration": True, "PublishCloudWatchMetricsEnabled": True,
                     "BytesScannedCutoffPerQuery": 2_000_000_000}
    try:
        wg = athena.get_work_group(WorkGroup="radar")["WorkGroup"]
        if (wg["Configuration"].get("ResultConfiguration", {}).get("OutputLocation") != f"s3://{bucket}/query-results/"
                or not wg["Configuration"].get("EnforceWorkGroupConfiguration")
                or wg["Configuration"].get("BytesScannedCutoffPerQuery") != 2_000_000_000):
            raise RuntimeError("Existing Athena workgroup has unexpected settings")
    except athena.exceptions.InvalidRequestException:
        athena.create_work_group(Name="radar", Configuration=configuration,
                                Tags=[{"Key": "Project", "Value": PROJECT}])
    groups = ec2.describe_security_groups(Filters=[{"Name": "group-name", "Values": [PROJECT]},
                                                   {"Name": "vpc-id", "Values": [vpc["VpcId"]]}])["SecurityGroups"]
    if groups:
        if ({t["Key"]: t["Value"] for t in groups[0].get("Tags", [])}.get("Project") != PROJECT
                or groups[0]["IpPermissions"]):
            raise RuntimeError("Existing security group is unowned or already has ingress; review manually")
        sg = groups[0]["GroupId"]
    else:
        sg = ec2.create_security_group(GroupName=PROJECT, Description="Radar: SSM administration, no SSH",
                                       VpcId=vpc["VpcId"])["GroupId"]
        ec2.create_tags(Resources=[sg], Tags=[{"Key": "Project", "Value": PROJECT}])
    reservations = ec2.describe_instances(Filters=[{"Name": "tag:Project", "Values": [PROJECT]},
        {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]}])["Reservations"]
    instances = [i for r in reservations for i in r["Instances"]]
    if len(instances) > 1:
        raise RuntimeError("Multiple Radar instances; inspect before continuing")
    if instances:
        instance = instances[0]
    else:
        userdata = """#!/bin/bash
set -euo pipefail
dnf install -y python3.11 python3.11-pip nginx amazon-cloudwatch-agent
mkdir -p /opt/radar/data /opt/radar/evidence
chown -R ec2-user:ec2-user /opt/radar
systemctl enable --now amazon-ssm-agent
"""
        instance = ec2.run_instances(ImageId=ami, InstanceType="t3.medium", MinCount=1, MaxCount=1,
            IamInstanceProfile={"Arn": profile}, CreditSpecification={"CpuCredits": "standard"},
            MetadataOptions={"HttpTokens": "required", "HttpEndpoint": "enabled", "HttpPutResponseHopLimit": 1},
            NetworkInterfaces=[{"DeviceIndex": 0, "SubnetId": subnet["SubnetId"],
                                "AssociatePublicIpAddress": True, "Groups": [sg]}],
            BlockDeviceMappings=[{"DeviceName": "/dev/xvda", "Ebs": {"VolumeSize": 30,
                                  "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True}}],
            UserData=userdata, TagSpecifications=[{"ResourceType": kind, "Tags": [
                {"Key": "Name", "Value": PROJECT}, {"Key": "Project", "Value": PROJECT}]} for kind in ("instance", "volume")],
            ClientToken=f"{PROJECT}-20261214")["Instances"][0]
    plan.update(instance_id=instance["InstanceId"], security_group=sg)
    Path("deployment-state.json").write_text(json.dumps(plan, indent=2))
    print(json.dumps(plan, indent=2))


if __name__ == "__main__":
    main()
