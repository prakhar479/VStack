"""Uploader package for FRACTAL ingest and ABR encoding."""

from importlib import import_module
from typing import Any

__all__ = [
	"UploadError",
	"upload_video",
	"upload_chunk",
	"ABREncoder",
	"SegmentInfo",
	"TierOutput",
	"compute_visual_phash",
	"compute_audio_fp",
	"build_embedding",
	"compute_merkle_root",
]

_EXPORTS: dict[str, tuple[str, str]] = {
	"UploadError": (".main", "UploadError"),
	"upload_video": (".main", "upload_video"),
	"upload_chunk": (".main", "upload_chunk"),
	"ABREncoder": (".abr_encoder", "ABREncoder"),
	"SegmentInfo": (".abr_encoder", "SegmentInfo"),
	"TierOutput": (".abr_encoder", "TierOutput"),
	"compute_visual_phash": (".fingerprint", "compute_visual_phash"),
	"compute_audio_fp": (".fingerprint", "compute_audio_fp"),
	"build_embedding": (".fingerprint", "build_embedding"),
	"compute_merkle_root": (".merkle", "compute_merkle_root"),
}


def __getattr__(name: str) -> Any:
	if name not in _EXPORTS:
		raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
	module_name, attr_name = _EXPORTS[name]
	module = import_module(module_name, __name__)
	value = getattr(module, attr_name)
	globals()[name] = value
	return value
