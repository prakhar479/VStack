"""FRACTAL dashboard package."""

from importlib import import_module
from typing import Any

__all__ = [
	"app",
	"SystemCollector",
	"NodeState",
	"ClientState",
	"ChunkState",
]

_EXPORTS: dict[str, tuple[str, str]] = {
	"app": (".main", "app"),
	"SystemCollector": (".collector", "SystemCollector"),
	"NodeState": (".collector", "NodeState"),
	"ClientState": (".collector", "ClientState"),
	"ChunkState": (".collector", "ChunkState"),
}


def __getattr__(name: str) -> Any:
	if name not in _EXPORTS:
		raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
	module_name, attr_name = _EXPORTS[name]
	module = import_module(module_name, __name__)
	value = getattr(module, attr_name)
	globals()[name] = value
	return value
