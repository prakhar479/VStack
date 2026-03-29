import heapq


class ReorderBuffer:
    def __init__(self) -> None:
        self._heap: list[tuple[int, int, bytes, dict]] = []
        self._next_expected = 0
        self._counter = 0

    def push(self, seq_num: int, chunk_bytes: bytes, manifest: dict) -> None:
        heapq.heappush(self._heap, (seq_num, self._counter, chunk_bytes, manifest))
        self._counter += 1

    def drain(self) -> list[tuple[bytes, dict]]:
        out: list[tuple[bytes, dict]] = []
        while self._heap and self._heap[0][0] == self._next_expected:
            _, _, data, manifest = heapq.heappop(self._heap)
            out.append((data, manifest))
            self._next_expected += 1
        return out
