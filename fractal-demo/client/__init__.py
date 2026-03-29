"""FRACTAL client package."""

from importlib import import_module
from typing import Any

__all__ = [
	"run_client",
	"P2PServer",
	"pick_free_port",
	"fetch_chunk",
	"FetchError",
	"IntegrityError",
	"SlidingWindowBandit",
	"TierSwitcher",
	"ShardCache",
	"ReorderBuffer",
]

_EXPORTS: dict[str, tuple[str, str]] = {
	"run_client": (".main", "run_client"),
	"P2PServer": (".p2p_server", "P2PServer"),
	"pick_free_port": (".p2p_server", "pick_free_port"),
	"fetch_chunk": (".fetcher", "fetch_chunk"),
	"FetchError": (".fetcher", "FetchError"),
	"IntegrityError": (".fetcher", "IntegrityError"),
	"SlidingWindowBandit": (".bandit", "SlidingWindowBandit"),
	"TierSwitcher": (".tier_switcher", "TierSwitcher"),
	"ShardCache": (".shard_cache", "ShardCache"),
	"ReorderBuffer": (".reorder_buffer", "ReorderBuffer"),
}


def __getattr__(name: str) -> Any:
	if name not in _EXPORTS:
		raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
	module_name, attr_name = _EXPORTS[name]
	module = import_module(module_name, __name__)
	value = getattr(module, attr_name)
	globals()[name] = value
	return value
