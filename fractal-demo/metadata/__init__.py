"""Metadata service package."""

from importlib import import_module
from typing import Any

__all__ = [
	"app",
	"require_token",
	"initialize_db",
	"close_db",
	"Tier",
	"EcFormat",
	"MorphState",
	"ErrorResponse",
	"ChunkRegisterRequest",
	"ChunkRegisterResponse",
	"ShardRegisterRequest",
	"ShardRegisterResponse",
	"ManifestShard",
	"ManifestInitSegment",
	"ManifestChunk",
	"ManifestResponse",
	"ChunkEcPatchRequest",
	"ChunkEcPatchResponse",
	"DedupCheckRequest",
	"DedupCheckResponse",
	"NodeInfo",
	"NodesResponse",
	"NodeRegisterRequest",
	"PeerRegisterRequest",
	"PeerInfo",
	"PeersResponse",
]

_MODELS = [
	"Tier",
	"EcFormat",
	"MorphState",
	"ErrorResponse",
	"ChunkRegisterRequest",
	"ChunkRegisterResponse",
	"ShardRegisterRequest",
	"ShardRegisterResponse",
	"ManifestShard",
	"ManifestInitSegment",
	"ManifestChunk",
	"ManifestResponse",
	"ChunkEcPatchRequest",
	"ChunkEcPatchResponse",
	"DedupCheckRequest",
	"DedupCheckResponse",
	"NodeInfo",
	"NodesResponse",
	"NodeRegisterRequest",
	"PeerRegisterRequest",
	"PeerInfo",
	"PeersResponse",
]

_EXPORTS: dict[str, tuple[str, str]] = {
	"app": (".main", "app"),
	"require_token": (".auth", "require_token"),
	"initialize_db": (".db", "initialize_db"),
	"close_db": (".db", "close_db"),
}
for _name in _MODELS:
	_EXPORTS[_name] = (".models", _name)


def __getattr__(name: str) -> Any:
	if name not in _EXPORTS:
		raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
	module_name, attr_name = _EXPORTS[name]
	module = import_module(module_name, __name__)
	value = getattr(module, attr_name)
	globals()[name] = value
	return value
