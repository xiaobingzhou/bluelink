"""outbox 单元测试：落盘、持久化、按设备送达、删除与容量上限。"""

import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "server" / "shared"))

from outbox import Outbox, OutboxFull  # noqa: E402


def test_add_and_load():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "outbox"
        ob = Outbox(root)
        ob.load()
        entry = ob.add("../报告.txt", "text/plain", b"hello")
        assert entry["name"] == "报告.txt"
        assert (root / entry["blob_id"]).read_bytes() == b"hello"
        assert entry["delivered"] == []

        again = Outbox(root)
        again.load()
        loaded = again.get(entry["blob_id"])
        assert loaded and loaded["name"] == "报告.txt"
        assert loaded["size"] == 5
        assert len(loaded["sha256"]) == 64
        print("PASS add/load 持久化")


def test_delivery_per_device():
    with tempfile.TemporaryDirectory() as td:
        ob = Outbox(Path(td) / "outbox")
        ob.load()
        blob_id = ob.add("a.txt", "text/plain", b"abc")["blob_id"]
        assert [e["blob_id"] for e in ob.pending_for("dev-a")] == [blob_id]
        assert ob.mark_delivered(blob_id, "dev-a")
        assert ob.pending_for("dev-a") == []
        assert [e["blob_id"] for e in ob.pending_for("dev-b")] == [blob_id]
        assert ob.get(blob_id)["delivered"] == ["dev-a"]

        assert ob.clear_delivered(blob_id)
        assert len(ob.pending_for("dev-a")) == 1
        print("PASS 按设备记录送达/重发")


def test_delete_and_total():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "outbox"
        ob = Outbox(root)
        ob.load()
        entry = ob.add("a.bin", "", b"12345")
        assert ob.total_bytes() == 5
        assert ob.summary()["items"][0]["delivered_count"] == 0
        assert ob.delete(entry["blob_id"])
        assert ob.total_bytes() == 0
        assert not (root / entry["blob_id"]).exists()
        assert not ob.delete(entry["blob_id"])
        print("PASS 删除/总量统计")


def test_limit_and_missing_file():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "outbox"
        ob = Outbox(root, limit=5)
        ob.load()
        entry = ob.add("a.bin", "", b"12345")
        try:
            ob.add("b.bin", "", b"6")
            assert False, "应该触发 OutboxFull"
        except OutboxFull as e:
            assert "队列已满" in str(e)

        # 文件被手动删掉后，重新加载应丢弃该条目
        (root / entry["blob_id"]).unlink()
        again = Outbox(root, limit=5)
        again.load()
        assert again.summary()["items"] == []
        print("PASS 容量上限/丢失文件清理")


if __name__ == "__main__":
    test_add_and_load()
    test_delivery_per_device()
    test_delete_and_total()
    test_limit_and_missing_file()
    print("全部通过")
