from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


Tier = Literal["720p", "1080p", "4K"]
EcFormat = Literal["REP_3", "RS_4_2", "RS_10_4"]
MorphState = Literal["STABLE", "PREPARING", "DISTRIBUTED", "CLEANUP"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorResponse(StrictModel):
    error: str
    detail: str


class ChunkRegisterRequest(StrictModel):
    chunk_id: str
    video_id: str
    seq_num: int
    quality_tier: Tier
    is_init_segment: bool = False
    duration_ms: int | None = None
    semantic_ref_id: str | None = None
    visual_phash: str | None = None
    audio_fp: str | None = None
    merkle_root: str
    raw_size: int = Field(ge=0)


class ChunkRegisterResponse(StrictModel):
    chunk_id: str


class ShardRegisterRequest(StrictModel):
    shard_id: str
    chunk_id: str
    epoch: int = Field(ge=1)
    shard_index: int = Field(ge=0)
    node_url: str
    shard_hash: str


class ShardRegisterResponse(StrictModel):
    shard_id: str


class ManifestShard(StrictModel):
    shard_id: str
    shard_index: int
    node_url: str
    shard_hash: str


class ManifestInitSegment(StrictModel):
    chunk_id: str
    merkle_root: str
    raw_size: int
    shards: list[ManifestShard]
    format: EcFormat
    epoch: int


class ManifestChunk(StrictModel):
    chunk_id: str
    seq_num: int
    duration_ms: int | None = None
    format: EcFormat
    epoch: int
    merkle_root: str
    raw_size: int
    semantic_ref_id: str | None = None
    shards: list[ManifestShard]


class ManifestResponse(StrictModel):
    video_id: str
    quality_tier: Tier
    init_segment: ManifestInitSegment
    chunks: list[ManifestChunk]


class ChunkEcPatchRequest(StrictModel):
    morph_state: MorphState
    format: EcFormat | None = None
    epoch: int | None = Field(default=None, ge=1)
    dwell_until: str | None = None


class ChunkEcPatchResponse(StrictModel):
    chunk_id: str
    morph_state: MorphState


class DedupCheckRequest(StrictModel):
    visual_phash: str
    audio_fp: str
    quality_tier: Tier
    seq_num: int
    uploaded_chunk_id: str | None = None
    video_id: str | None = None


class DedupCheckResponse(StrictModel):
    duplicate: bool
    matched_chunk_id: str | None = None


class NodeInfo(StrictModel):
    node_url: str
    shard_count: int


class NodesResponse(StrictModel):
    nodes: list[NodeInfo]


class NodeRegisterRequest(StrictModel):
    node_url: str


class PeerRegisterRequest(StrictModel):
    peer_id: str
    listen_addr: str
    video_ids: list[str]


class PeerInfo(StrictModel):
    peer_id: str
    listen_addr: str


class PeersResponse(StrictModel):
    peers: list[PeerInfo]
