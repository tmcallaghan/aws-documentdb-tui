from __future__ import annotations

import argparse
import sys
from typing import Optional

import boto3
import botocore.session

from src.app import run


def config_file_region(profile: Optional[str]) -> Optional[str]:
    """Region set for the profile in ~/.aws/config (or $AWS_CONFIG_FILE)."""
    return botocore.session.Session(profile=profile).get_scoped_config().get("region")


def create_session(profile: Optional[str], region: Optional[str]) -> boto3.Session:
    """Build a session; region precedence is --region, ~/.aws/config, then env vars."""
    region = region or config_file_region(profile)
    session = boto3.Session(profile_name=profile, region_name=region)
    if not session.region_name:
        raise ValueError(
            "no AWS region configured; set 'region' in ~/.aws/config or pass --region"
        )
    return session


def main() -> None:
    parser = argparse.ArgumentParser(description="TUI for Amazon DocumentDB")
    parser.add_argument("--profile", help="AWS profile name")
    parser.add_argument("--region", help="AWS region name (default: from ~/.aws/config)")
    args = parser.parse_args()

    try:
        session = create_session(args.profile, args.region)
    except Exception as e:
        print(f"Failed to create AWS session: {e}", file=sys.stderr)
        sys.exit(1)

    run(session)


if __name__ == "__main__":
    main()
