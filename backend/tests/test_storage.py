import boto3
import pytest
from moto import mock_aws

from genie_ai.config import Settings
from genie_ai.connectors.storage import LocalStore, S3Store


@mock_aws
def test_s3_store_prefix_range_and_listing():
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="genie")
    st = S3Store(Settings(storage_backend="s3", s3_bucket="genie", s3_prefix="uat/", s3_region="us-east-1"))
    st.put("incidents/incoming/abc12345/log.txt", b"0123456789", "text/plain")
    assert [o.key for o in st.list("incidents/")] == ["incidents/incoming/abc12345/log.txt"]
    assert st.get("incidents/incoming/abc12345/log.txt", max_bytes=4) == b"6789"
    assert st.exists("incidents/incoming/abc12345/log.txt") and not st.exists("nope.json")
    raw = boto3.client("s3", region_name="us-east-1").list_objects_v2(Bucket="genie")["Contents"]
    assert raw[0]["Key"].startswith("uat/")


def test_keys_cannot_escape(tmp_path):
    st = LocalStore(tmp_path)
    for bad in ("../x", "/etc/passwd", "a/../../b", ""):
        with pytest.raises(ValueError):
            st.put(bad, b"x")
    st.put("a/b.json", b"{}")
    assert st.get("a/b.json") == b"{}"
