"""blob 传输：文本与文件共用，含分片重组、SHA256 校验、断点续传。"""

import base64
import hashlib
from dataclasses import dataclass, field


@dataclass
class BlobTransfer:
    blob_id: str
    kind: str
    name: str
    mime: str
    size: int
    chunk_count: int
    sha256: str
    src: str = ""
    parts: dict[int, bytes] = field(default_factory=dict)

    def add_part(self, index: int, data_b64: str):
        self.parts[index] = base64.b64decode(data_b64)

    def missing(self) -> list[int]:
        return [i for i in range(self.chunk_count) if i not in self.parts]

    def is_complete(self) -> bool:
        return len(self.parts) == self.chunk_count

    def data(self) -> bytes:
        return b"".join(self.parts[i] for i in range(self.chunk_count))

    def verify(self) -> bool:
        return hashlib.sha256(self.data()).hexdigest() == self.sha256


class BlobRegistry:
    def __init__(self, limit: int):
        self.limit = limit
        self.transfers: dict[str, BlobTransfer] = {}

    def begin(self, blob_id: str, kind: str, name: str, mime: str, size: int,
              chunk_count: int, sha256: str) -> tuple[bool, str]:
        if size > self.limit:
            return False, "文件超过大小上限"
        t = BlobTransfer(blob_id, kind, name, mime, size, chunk_count, sha256)
        self.transfers[blob_id] = t
        return True, ""

    def add_part(self, blob_id: str, index: int, data_b64: str) -> BlobTransfer | None:
        t = self.transfers.get(blob_id)
        if not t:
            return None
        t.add_part(index, data_b64)
        return t

    def remove(self, blob_id: str):
        self.transfers.pop(blob_id, None)
