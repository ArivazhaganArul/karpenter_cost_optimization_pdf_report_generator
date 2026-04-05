import boto3
import json

OUTPUT_FILE = "instance_specs.json"
REGION = "eu-west-1"


def fetch_instance_specs():
    session = boto3.Session(profile_name="dataplatform-noprd")
    ec2 = session.client("ec2", region_name=REGION)

    instance_specs = {}

    paginator = ec2.get_paginator("describe_instance_types")

    print("Fetching instance specs from AWS...")

    for page in paginator.paginate():
        for it in page["InstanceTypes"]:
            name = it["InstanceType"]

            vcpu = it["VCpuInfo"]["DefaultVCpus"]
            memory = it["MemoryInfo"]["SizeInMiB"] // 1024

            instance_specs[name] = {
                "cpu": vcpu,
                "mem": memory
            }

    return instance_specs


def save_to_file(data):
    with open(OUTPUT_FILE, "w") as f:
        json.dump(data, f, indent=2)

    print(f"✅ Instance specs saved to {OUTPUT_FILE}")


if __name__ == "__main__":
    specs = fetch_instance_specs()
    save_to_file(specs)