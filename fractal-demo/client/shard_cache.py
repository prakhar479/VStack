import asyncio
from collections import OrderedDict


class ShardCache:
    """
    In-memory LRU cache mapping shard_id -> (bytes, shard_hash).
    """

    MAX_ENTRIES = 500

    def __init__(self) -> None:
        self._store: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def put(self, shard_id: str, data: bytes, shard_hash: str) -> None:
        async with self._lock:
            self._store[shard_id] = (data, shard_hash)
            self._store.move_to_end(shard_id)
            if len(self._store) > self.MAX_ENTRIES:
                self._store.popitem(last=False)

    async def get(self, shard_id: str) -> tuple[bytes, str] | None:
        async with self._lock:
            if shard_id in self._store:
                self._store.move_to_end(shard_id)
                return self._store[shard_id]
            return None

    async def get_hash(self, shard_id: str) -> str | None:
        result = await self.get(shard_id)
        return result[1] if result else None
