"""FRACTAL meta-engine package."""

from importlib import import_module
from typing import Any

__all__ = [
	"main",
	"determine_target",
	"trigger_morph",
	"run_observer",
	"run_recovery",
]

_EXPORTS: dict[str, tuple[str, str]] = {
	"main": (".main", "main"),
	"determine_target": (".observer", "determine_target"),
	"trigger_morph": (".observer", "trigger_morph"),
	"run_observer": (".observer", "run_observer"),
	"run_recovery": (".saga_recovery", "run_recovery"),
}


def __getattr__(name: str) -> Any:
	if name not in _EXPORTS:
		raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
	module_name, attr_name = _EXPORTS[name]
	module = import_module(module_name, __name__)
	value = getattr(module, attr_name)
	globals()[name] = value
	return value
