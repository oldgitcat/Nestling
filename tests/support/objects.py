"""In-memory storage test double."""

from __future__ import annotations


class InMemoryObjects:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def ensure_bucket(self) -> None:
        return None

    def ready(self) -> bool:
        return True

    def put_bytes(self, key: str, data: bytes, media_type: str = "application/octet-stream") -> None:
        self.data[key] = data

    def put_stream(self, key: str, stream, size: int, media_type: str = "application/octet-stream") -> None:
        data = stream.read()
        if len(data) != size:
            raise IOError(f"short upload: {len(data)} of {size} bytes")
        self.data[key] = data

    def get_bytes(self, key: str) -> bytes:
        return self.data[key]

    def delete_bytes(self, key: str) -> None:
        self.data.pop(key, None)

    def iter_bytes(self, key: str, chunk_size: int = 65536):
        data = self.data[key]
        for index in range(0, len(data), chunk_size):
            yield data[index : index + chunk_size]
