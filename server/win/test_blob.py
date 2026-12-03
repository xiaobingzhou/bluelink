"""blob 单元测试：分片、校验、断点续传、上限拒绝。"""

import base64
import hashlib
import os
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "shared"))

from blob import BlobRegistry  # noqa: E402
from protocol import BLE_FILE_LIMIT  # noqa: E402


def test_blob_complete_and_verify():
    payload = b"Hello BlueLink! " * 100
    sha = hashlib.sha256(payload).hexdigest()
    chunks = [payload[i:i+64] for i in range(0, len(payload), 64)]

    reg = BlobRegistry(BLE_FILE_LIMIT)
    ok, err = reg.begin("b1", "file", "test.txt", "text/plain", len(payload), len(chunks), sha)
    assert ok, err
    for i, c in enumerate(chunks):
        reg.add_part("b1", i, base64.b64encode(c).decode())
    t = reg.transfers["b1"]
    assert t.is_complete()
    assert t.verify()
    assert t.data() == payload
    print("PASS blob 收齐与 SHA256 校验")


def test_blob_resume():
    payload = os.urandom(1000)
    sha = hashlib.sha256(payload).hexdigest()
    chunks = [payload[i:i+64] for i in range(0, len(payload), 64)]
    reg = BlobRegistry(BLE_FILE_LIMIT)
    reg.begin("b2", "file", "x.bin", "application/octet-stream", len(payload), len(chunks), sha)
    # 只收到部分
    for i in [0, 1, 3, 5]:
        reg.add_part("b2", i, base64.b64encode(chunks[i]).decode())
    t = reg.transfers["b2"]
    missing = set(t.missing())
    assert missing == set(range(len(chunks))) - {0, 1, 3, 5}
    # 补缺片
    for i in t.missing():
        reg.add_part("b2", i, base64.b64encode(chunks[i]).decode())
    assert t.verify()
    print("PASS blob 断点续传")


def test_blob_size_limit():
    reg = BlobRegistry(100)
    ok, err = reg.begin("b3", "file", "big.bin", "", 200, 4, "x")
    assert not ok and "上限" in err
    print("PASS blob 超上限拒绝")


if __name__ == "__main__":
    test_blob_complete_and_verify()
    test_blob_resume()
    test_blob_size_limit()
    print("全部通过")
