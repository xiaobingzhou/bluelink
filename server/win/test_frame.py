"""帧编解码单元测试：验证分片重组与多连接隔离。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "shared"))

from frame import UplinkAssembler, encode as frame_encode  # noqa: E402


def test_single_message():
    got = []
    a = UplinkAssembler(lambda cid, data: got.append((cid, data)))
    payload = b'{"type":"text","data":{"text":"hello"}}'
    frames = frame_encode(payload, msg_id=1, chunk_size=10)
    assert len(frames) > 1
    for f in frames:
        a.feed("conn-A", f)
    assert len(got) == 1
    assert got[0] == ("conn-A", payload)
    print("PASS 单消息分片重组")


def test_multi_connection_isolation():
    got = []
    a = UplinkAssembler(lambda cid, data: got.append((cid, data)))
    p1 = b'{"type":"text","data":{"text":"from A"}}'
    p2 = b'{"type":"text","data":{"text":"from B"}}'
    # 两条连接都从 msg_id=0 开始，不应互相清流（这是 BlueSend 的 bug）
    for f in frame_encode(p1, 0, 12):
        a.feed("conn-A", f)
    for f in frame_encode(p2, 0, 12):
        a.feed("conn-B", f)
    assert len(got) == 2, f"应有两条消息，实际 {len(got)}"
    assert any(cid == "conn-A" and data == p1 for cid, data in got)
    assert any(cid == "conn-B" and data == p2 for cid, data in got)
    print("PASS 多连接隔离（不同设备 msg_id 都从 0 开始也不串）")


def test_interleaved():
    got = []
    a = UplinkAssembler(lambda cid, data: got.append((cid, data)))
    fa = frame_encode(b'A' * 30, 1, 10)
    fb = frame_encode(b'B' * 30, 2, 10)
    # 交错喂入
    for i in range(3):
        a.feed("X", fa[i])
        a.feed("X", fb[i])
    assert len(got) == 2
    print("PASS 交错分片重组")


if __name__ == "__main__":
    test_single_message()
    test_multi_connection_isolation()
    test_interleaved()
    print("全部通过")
