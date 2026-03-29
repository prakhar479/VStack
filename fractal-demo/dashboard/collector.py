import asyncio
from collections import deque
from dataclasses import asdict, dataclass, field
from threading import Lock
from typing import Any

MAX_EVENTS = 500
MAX_TRANSITIONS = 100


@dataclass
class NodeState:
    node_url: str
    circuit_state: str = "UNKNOWN"
    shard_count: int = 0
    last_seen: str = ""
    recent_latencies: deque[float] = field(default_factory=lambda: deque(maxlen=20))


@dataclass
class ClientState:
    client_id: str
    current_tier: str = "1080p"
    ewma_mbps: float = 0.0
    chunks_played: int = 0
    p2p_addr: str = ""
    last_seen: str = ""


@dataclass
class ChunkState:
    chunk_id: str
    video_id: str = ""
    heat_score: float = 100.0
    format: str = "REP_3"
    morph_state: str = "STABLE"


class SystemCollector:
    def __init__(self) -> None:
        self.nodes: dict[str, NodeState] = {}
        self.clients: dict[str, ClientState] = {}
        self.chunks: dict[str, ChunkState] = {}
        self.events: deque[dict[str, Any]] = deque(maxlen=MAX_EVENTS)
        self.saga_transitions: deque[dict[str, Any]] = deque(maxlen=MAX_TRANSITIONS)
        self.stats: dict[str, int] = {
            "total_morphs": 0,
            "dedup_hits": 0,
            "integrity_fails": 0,
            "etag_hits": 0,
            "rs_verify_fails": 0,
            "tier_switches": 0,
            "total_chunks_registered": 0,
        }
        self.demo_flow: dict[str, Any] = {
            "phase": "idle",
            "video_id": "",
            "source_name": "",
            "source_bytes": 0,
            "metadata_url": "",
            "upload_seconds": None,
            "playback_seconds": None,
            "upload_chunks_seen": 0,
            "playback_chunks_seen": 0,
            "dedup_hits_seen": 0,
            "last_error": "",
            "updated_at": "",
        }
        self._lock = Lock()
        self._subscribers: list[asyncio.Queue] = []

    def _ensure_node(self, node_url: str) -> NodeState:
        if node_url not in self.nodes:
            self.nodes[node_url] = NodeState(node_url=node_url)
        return self.nodes[node_url]

    def _ensure_client(self, client_id: str) -> ClientState:
        if client_id not in self.clients:
            self.clients[client_id] = ClientState(client_id=client_id)
        return self.clients[client_id]

    def _ensure_chunk(self, chunk_id: str) -> ChunkState:
        if chunk_id not in self.chunks:
            self.chunks[chunk_id] = ChunkState(chunk_id=chunk_id)
        return self.chunks[chunk_id]

    def _dispatch_to_subscribers(self, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                continue

    def ingest(self, event: dict[str, Any]) -> None:
        with self._lock:
            self.events.appendleft(event)
            self._dispatch_to_subscribers(event)

            ev = event.get("event", "")

            if ev.startswith("ui_"):
                self.demo_flow["updated_at"] = event.get("ts", "")

            if ev == "ui_upload_requested":
                self.demo_flow.update(
                    {
                        "phase": "upload_requested",
                        "video_id": str(event.get("video_id", "")),
                        "source_name": str(event.get("source_name", "")),
                        "source_bytes": int(event.get("source_bytes", 0) or 0),
                        "metadata_url": str(event.get("metadata_url", "")),
                        "upload_seconds": None,
                        "playback_seconds": None,
                        "upload_chunks_seen": 0,
                        "playback_chunks_seen": 0,
                        "dedup_hits_seen": 0,
                        "last_error": "",
                    }
                )

            elif ev == "ui_upload_staged":
                self.demo_flow.update(
                    {
                        "phase": "upload_staged",
                        "video_id": str(event.get("video_id", self.demo_flow.get("video_id", ""))),
                        "source_name": str(event.get("source_name", self.demo_flow.get("source_name", ""))),
                        "source_bytes": int(event.get("source_bytes", self.demo_flow.get("source_bytes", 0)) or 0),
                        "metadata_url": str(event.get("metadata_url", self.demo_flow.get("metadata_url", ""))),
                        "last_error": "",
                    }
                )

            elif ev == "ui_upload_started":
                self.demo_flow["phase"] = "uploading"

            elif ev == "ui_upload_completed":
                self.demo_flow.update(
                    {
                        "phase": "uploaded",
                        "video_id": str(event.get("video_id", self.demo_flow.get("video_id", ""))),
                        "metadata_url": str(event.get("metadata_url", self.demo_flow.get("metadata_url", ""))),
                        "upload_seconds": float(event.get("upload_seconds", 0.0) or 0.0),
                        "last_error": "",
                    }
                )

            elif ev == "ui_upload_failed":
                self.demo_flow.update(
                    {
                        "phase": "upload_failed",
                        "video_id": str(event.get("video_id", self.demo_flow.get("video_id", ""))),
                        "metadata_url": str(event.get("metadata_url", self.demo_flow.get("metadata_url", ""))),
                        "last_error": str(event.get("detail", "upload_failed")),
                    }
                )

            elif ev == "ui_playback_started":
                self.demo_flow.update(
                    {
                        "phase": "playing",
                        "video_id": str(event.get("video_id", self.demo_flow.get("video_id", ""))),
                        "metadata_url": str(event.get("metadata_url", self.demo_flow.get("metadata_url", ""))),
                        "last_error": "",
                    }
                )

            elif ev == "ui_playback_completed":
                self.demo_flow.update(
                    {
                        "phase": "playback_completed",
                        "video_id": str(event.get("video_id", self.demo_flow.get("video_id", ""))),
                        "metadata_url": str(event.get("metadata_url", self.demo_flow.get("metadata_url", ""))),
                        "playback_seconds": float(event.get("playback_seconds", 0.0) or 0.0),
                        "last_error": "",
                    }
                )

            elif ev == "ui_playback_failed":
                self.demo_flow.update(
                    {
                        "phase": "playback_failed",
                        "video_id": str(event.get("video_id", self.demo_flow.get("video_id", ""))),
                        "metadata_url": str(event.get("metadata_url", self.demo_flow.get("metadata_url", ""))),
                        "last_error": str(event.get("detail", "playback_failed")),
                    }
                )

            if ev == "circuit_state_change":
                node = self._ensure_node(event.get("node_url", ""))
                node.circuit_state = event.get("to_state", "UNKNOWN")
                node.last_seen = event.get("ts", "")

            elif ev in ("shard_get", "shard_put", "shard_get_304", "shard_delete"):
                node = self._ensure_node(event.get("node_url", ""))
                node.last_seen = event.get("ts", "")
                if ev == "shard_get" and "latency_ms" in event:
                    try:
                        node.recent_latencies.append(float(event["latency_ms"]))
                    except (TypeError, ValueError):
                        pass
                if ev == "shard_get_304":
                    self.stats["etag_hits"] += 1

            elif ev == "morph_saga_transition":
                self.saga_transitions.appendleft(event)
                chunk = self._ensure_chunk(event.get("chunk_id", ""))
                chunk.morph_state = event.get("to_state", chunk.morph_state)
                if event.get("to_state") == "STABLE" and event.get("from_state") == "CLEANUP":
                    self.stats["total_morphs"] += 1

            elif ev == "heat_update":
                chunk = self._ensure_chunk(event.get("chunk_id", ""))
                chunk.heat_score = float(event.get("new_heat", chunk.heat_score))
                chunk.format = event.get("format", chunk.format)

            elif ev == "throughput_sample":
                client = self._ensure_client(event.get("client_id", ""))
                client.ewma_mbps = float(event.get("ewma_mbps", client.ewma_mbps))
                client.current_tier = event.get("current_tier", client.current_tier)
                client.last_seen = event.get("ts", "")

            elif ev == "chunk_played":
                client = self._ensure_client(event.get("client_id", ""))
                client.chunks_played += 1
                if self.demo_flow.get("phase") == "playing":
                    self.demo_flow["playback_chunks_seen"] = int(self.demo_flow.get("playback_chunks_seen", 0)) + 1

            elif ev == "tier_switch":
                client = self._ensure_client(event.get("client_id", ""))
                client.current_tier = event.get("to_tier", client.current_tier)
                self.stats["tier_switches"] += 1

            elif ev == "dedup_match":
                self.stats["dedup_hits"] += 1
                if self.demo_flow.get("phase") in {"upload_requested", "uploading", "uploaded"}:
                    self.demo_flow["dedup_hits_seen"] = int(self.demo_flow.get("dedup_hits_seen", 0)) + 1

            elif ev == "integrity_fail":
                self.stats["integrity_fails"] += 1

            elif ev == "rs_verify_fail":
                self.stats["rs_verify_fails"] += 1

            elif ev == "chunk_registered":
                chunk = self._ensure_chunk(event.get("chunk_id", ""))
                chunk.video_id = event.get("video_id", chunk.video_id)
                self.stats["total_chunks_registered"] += 1
                if self.demo_flow.get("phase") in {"upload_requested", "uploading", "uploaded"}:
                    self.demo_flow["upload_chunks_seen"] = int(self.demo_flow.get("upload_chunks_seen", 0)) + 1

            elif ev == "shard_registered":
                node = self._ensure_node(event.get("node_url", ""))
                node.shard_count += 1

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "nodes": {
                    url: {
                        **asdict(node),
                        "recent_latencies": list(node.recent_latencies),
                    }
                    for url, node in self.nodes.items()
                },
                "clients": {cid: asdict(client) for cid, client in self.clients.items()},
                "chunks": {cid: asdict(chunk) for cid, chunk in self.chunks.items()},
                "saga_transitions": list(self.saga_transitions),
                "recent_events": list(self.events)[:50],
                "stats": dict(self.stats),
                "demo_flow": dict(self.demo_flow),
            }

    async def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        with self._lock:
            self._subscribers.append(queue)
        return queue

    async def unsubscribe(self, queue: asyncio.Queue) -> None:
        with self._lock:
            if queue in self._subscribers:
                self._subscribers.remove(queue)
