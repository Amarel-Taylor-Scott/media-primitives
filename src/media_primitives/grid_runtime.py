"""Configuration settings grid runtime for media-primitives."""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ENV_GRID_KEY = "MEDIA_PRIMITIVES_GRID_PATH"
GRID_FILENAME = "media_primitives_grid.json"


class GridError(ValueError):
    """Raised when configuration grid loading or bounds validation fails."""


@dataclass(frozen=True)
class MediaPrimitivesConfig:
    """Resolved immutable configuration snapshot for a single regime."""

    schema_id: str
    generation: int
    regime: str
    values: dict[str, Any]
    constants: dict[str, Any]
    conformance: dict[str, Any]

    def get_int(self, key: str) -> int:
        return int(self.values[key])

    def get_float(self, key: str) -> float:
        return float(self.values[key])

    def get_bool(self, key: str) -> bool:
        return bool(self.values[key])

    def const(self, key: str) -> Any:
        return self.constants[key]

    def diag(self, key: str) -> str:
        codes = self.constants["diagnostic_codes"]
        return str(codes[key])

    def channel_layout(self) -> str:
        layouts = self.constants["audio_channel_layouts"]
        channels_key = str(self.get_int("audio_channels"))
        if channels_key not in layouts:
            raise GridError(f"No channel layout configured for audio_channels={channels_key}")
        return str(layouts[channels_key])

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_id": self.schema_id,
            "generation": self.generation,
            "regime": self.regime,
            "values": copy.deepcopy(self.values),
            "constants_keys": sorted(self.constants.keys()),
        }


def default_grid_path() -> Path:
    env_override = os.environ.get(ENV_GRID_KEY, "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()
    pkg_candidate = Path(__file__).resolve().parent / "config" / GRID_FILENAME
    if pkg_candidate.is_file():
        return pkg_candidate
    return Path(__file__).resolve().parent.parent.parent / "config" / GRID_FILENAME


def _clamp_value(axis_name: str, spec: dict[str, Any], value: Any) -> Any:
    kind = str(spec["kind"])
    if kind == "boolean":
        if not isinstance(value, bool):
            raise GridError(f"Axis '{axis_name}' expects boolean, got {value!r}")
        return value
    if kind == "integer_range":
        if isinstance(value, bool) or not isinstance(value, int):
            raise GridError(f"Axis '{axis_name}' expects integer, got {value!r}")
        if value < int(spec["low"]) or value > int(spec["high"]):
            raise GridError(
                f"Axis '{axis_name}' value {value} out of bounds [{spec['low']}, {spec['high']}]"
            )
        return value
    if kind == "float_range":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise GridError(f"Axis '{axis_name}' expects numeric, got {value!r}")
        num = float(value)
        if num < float(spec["low"]) or num > float(spec["high"]):
            raise GridError(
                f"Axis '{axis_name}' value {num} out of bounds [{spec['low']}, {spec['high']}]"
            )
        return num
    raise GridError(f"Unsupported axis kind '{kind}' on '{axis_name}'")


def load_config(
    *,
    grid_path: str | Path | None = None,
    regime: str | None = None,
    overrides: dict[str, Any] | None = None,
) -> MediaPrimitivesConfig:
    """Load, validate, and resolve a configuration settings grid regime."""
    resolved = Path(grid_path).expanduser().resolve() if grid_path else default_grid_path()
    if not resolved.is_file():
        raise GridError(f"Grid file not found: {resolved}")
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    active_regime = regime or str(raw["default_regime"])
    regimes = raw.get("regimes", {})
    if active_regime not in regimes:
        raise GridError(f"Unknown regime '{active_regime}'; available: {sorted(regimes)}")
    axes = raw["axes"]
    merged = copy.deepcopy(regimes[active_regime])
    if overrides:
        merged.update(overrides)
    validated: dict[str, Any] = {}
    for axis_name, spec in axes.items():
        if axis_name not in merged:
            raise GridError(f"Regime '{active_regime}' missing axis '{axis_name}'")
        validated[axis_name] = _clamp_value(axis_name, spec, merged[axis_name])

    constants = copy.deepcopy(raw.get("constants", {}))
    even_div = int(constants["even_divisor"])
    if validated["target_width_px"] % even_div != 0:
        raise GridError("Constraint violated: target_width_px must be divisible by even_divisor")
    if validated["target_height_px"] % even_div != 0:
        raise GridError("Constraint violated: target_height_px must be divisible by even_divisor")
    layouts = constants.get("audio_channel_layouts", {})
    if str(validated["audio_channels"]) not in layouts:
        raise GridError(
            f"Constraint violated: audio_channels={validated['audio_channels']} has no layout mapping"
        )

    return MediaPrimitivesConfig(
        schema_id=str(raw["schema_id"]),
        generation=int(raw["generation"]),
        regime=active_regime,
        values=validated,
        constants=constants,
        conformance=copy.deepcopy(raw.get("conformance", {})),
    )
