"""Execute only after the user approves public web ingress and retained IP cost."""
import argparse
import json
from pathlib import Path
import boto3

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approved", action="store_true")
    args = parser.parse_args()
    if not args.approved:
        raise SystemExit("Explicit approval required")
    state = json.loads(Path("deployment-state.json").read_text())
    ec2 = boto3.client("ec2", region_name=state["region"])
    addresses = ec2.describe_addresses(Filters=[{"Name": "tag:Project", "Values": ["open-source-radar"]}])["Addresses"]
    if len(addresses) > 1:
        raise RuntimeError("Multiple project IP addresses: review before continuing")
    address = addresses[0] if addresses else ec2.allocate_address(Domain="vpc", TagSpecifications=[{
        "ResourceType": "elastic-ip", "Tags": [{"Key": "Project", "Value": "open-source-radar"}]}])
    if address.get("InstanceId") not in (None, state["instance_id"]):
        raise RuntimeError("Project IP is attached to a different host")
    if address.get("InstanceId") != state["instance_id"]:
        ec2.associate_address(AllocationId=address["AllocationId"], InstanceId=state["instance_id"], AllowReassociation=False)
    group = ec2.describe_security_groups(GroupIds=[state["security_group"]])["SecurityGroups"][0]
    for port in (80, 443):
        exact = any(rule.get("IpProtocol") == "tcp" and rule.get("FromPort") == port and rule.get("ToPort") == port
                    and any(r.get("CidrIp") == "0.0.0.0/0" for r in rule.get("IpRanges", [])) for rule in group["IpPermissions"])
        if not exact:
            ec2.authorize_security_group_ingress(GroupId=state["security_group"], IpPermissions=[{
                "IpProtocol": "tcp", "FromPort": port, "ToPort": port,
                "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "Radar HTTPS" if port == 443 else "ACME proofs and HTTPS redirect"}]}])
    state.update(elastic_ip=address["PublicIp"], allocation_id=address["AllocationId"])
    Path("deployment-state.json").write_text(json.dumps(state, indent=2))
    print(json.dumps({"public_ip": address["PublicIp"], "inbound_ports": [80, 443], "ssh": "closed"}))

if __name__ == "__main__":
    main()
