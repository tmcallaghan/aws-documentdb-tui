from __future__ import annotations

import pytest

from src.main import create_session

CONFIG = """[default]
region = eu-west-1

[profile other]
region = ap-southeast-2

[profile noregion]
output = json
"""


@pytest.fixture
def aws_config(tmp_path, monkeypatch):
    path = tmp_path / "config"
    path.write_text(CONFIG)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(path))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "missing"))
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    return path


def test_config_file_region_beats_env(aws_config):
    assert create_session(None, None).region_name == "eu-west-1"


def test_named_profile_region(aws_config):
    assert create_session("other", None).region_name == "ap-southeast-2"


def test_region_flag_wins(aws_config):
    assert create_session("other", "ca-central-1").region_name == "ca-central-1"


def test_env_used_when_config_has_no_region(aws_config):
    # boto3 reads AWS_DEFAULT_REGION (not AWS_REGION) as the env fallback
    assert create_session("noregion", None).region_name == "us-west-1"


def test_no_region_anywhere_is_an_error(aws_config, monkeypatch):
    monkeypatch.delenv("AWS_REGION")
    monkeypatch.delenv("AWS_DEFAULT_REGION")
    with pytest.raises(ValueError, match="no AWS region"):
        create_session("noregion", None)
