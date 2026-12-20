"""Filtergraph ordering validators and vertical clip filtergraph builders."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ffmpeg_escape import build_ass_filter_expr
from .grid_runtime import MediaPrimitivesConfig, load_config


class FilterGraphError(ValueError):
    """Raised when a filtergraph fails validation or build arguments are invalid."""


@dataclass(frozen=True)
class FilterDiagnostic:
    """Structured diagnostic emitted during filtergraph inspection."""

    code: str
    severity: str
    message: str
    chain_index: int
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "chain_index": self.chain_index,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class FilterValidationResult:
    """Aggregate result returned by validate_filtergraph."""

    valid: bool
    diagnostics: tuple[FilterDiagnostic, ...]
    chain_count: int
    audio_chain_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "chain_count": self.chain_count,
            "audio_chain_count": self.audio_chain_count,
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }


def _split_unescaped(text: str, delimiter: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    in_single_quote = False
    escaped = False
    for ch in text:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and not in_single_quote:
            buf.append(ch)
            escaped = True
            continue
        if ch == "'":
            in_single_quote = not in_single_quote
            buf.append(ch)
            continue
        if ch == delimiter and not in_single_quote:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf))
    return parts


def _brackets_balanced(chain: str) -> bool:
    depth = 0
    in_single_quote = False
    escaped = False
    for ch in chain:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and not in_single_quote:
            escaped = True
            continue
        if ch == "'":
            in_single_quote = not in_single_quote
            continue
        if not in_single_quote:
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth < 0:
                    return False
    return depth == 0 and not in_single_quote


def _strip_pad_labels(token: str) -> str:
    s = token.strip()
    while s.startswith("["):
        end = s.find("]")
        if end < 0:
            break
        s = s[end + 1 :].lstrip()
    while s.endswith("]"):
        start = s.rfind("[")
        if start < 0:
            break
        # Do not strip escaped trailing brackets belonging to option values.
        if start > 0 and s[start - 1] == "\\":
            break
        s = s[:start].rstrip()
    return s


def _extract_filter_name(token: str) -> str:
    body = _strip_pad_labels(token)
    if not body:
        return ""
    return body.split("=", 1)[0].strip().lower()


def validate_filtergraph(
    graph: str,
    *,
    require_atrim_with_aresample: bool = False,
    cfg: MediaPrimitivesConfig | None = None,
) -> FilterValidationResult:
    """Validate bracket balance and atrim-before-aresample ordering on a filtergraph."""
    active_cfg = cfg or load_config()
    specs = active_cfg.const("filter_specs")
    atrim_name = str(specs["atrim_filter_name"])
    asetpts_name = str(specs["asetpts_filter_name"])
    aresample_name = str(specs["aresample_filter_name"])
    exempt_preds = {str(x).lower() for x in specs["exempt_aresample_predecessors"]}

    if not isinstance(graph, str) or not graph.strip():
        diag = FilterDiagnostic(
            code=active_cfg.diag("empty_graph"),
            severity="error",
            message="Filtergraph string must be non-empty.",
            chain_index=-1,
        )
        return FilterValidationResult(
            valid=False,
            diagnostics=(diag,),
            chain_count=0,
            audio_chain_count=0,
        )

    chains = [c.strip() for c in _split_unescaped(graph, ";") if c.strip()]
    if not chains:
        diag = FilterDiagnostic(
            code=active_cfg.diag("empty_graph"),
            severity="error",
            message="Filtergraph contains no active filter chains.",
            chain_index=-1,
        )
        return FilterValidationResult(
            valid=False,
            diagnostics=(diag,),
            chain_count=0,
            audio_chain_count=0,
        )

    diagnostics: list[FilterDiagnostic] = []
    audio_chain_count = 0

    for idx, chain in enumerate(chains):
        if not _brackets_balanced(chain):
            diagnostics.append(
                FilterDiagnostic(
                    code=active_cfg.diag("unbalanced_brackets"),
                    severity="error",
                    message="Unbalanced unescaped brackets or unclosed quote in filter chain.",
                    chain_index=idx,
                    detail=chain,
                )
            )
        filters = [name for name in (_extract_filter_name(tok) for tok in _split_unescaped(chain, ",")) if name]
        has_atrim = atrim_name in filters
        has_aresample = aresample_name in filters
        if has_atrim or has_aresample:
            audio_chain_count += 1

        if has_atrim and has_aresample:
            first_atrim = filters.index(atrim_name)
            first_aresample = filters.index(aresample_name)
            if first_aresample < first_atrim:
                diagnostics.append(
                    FilterDiagnostic(
                        code=active_cfg.diag("aresample_before_atrim"),
                        severity="error",
                        message="aresample must appear after atrim so trim bounds apply in source timebase.",
                        chain_index=idx,
                        detail=",".join(filters),
                    )
                )

        if has_atrim:
            first_atrim = filters.index(atrim_name)
            after_atrim = filters[first_atrim + 1 :]
            if asetpts_name not in after_atrim:
                diagnostics.append(
                    FilterDiagnostic(
                        code=active_cfg.diag("atrim_missing_asetpts"),
                        severity="error",
                        message="atrim must be followed by asetpts=PTS-STARTPTS in the same chain.",
                        chain_index=idx,
                        detail=",".join(filters),
                    )
                )

        if has_aresample and not has_atrim:
            first_aresample = filters.index(aresample_name)
            preceding = set(filters[:first_aresample])
            if not (preceding & exempt_preds):
                if require_atrim_with_aresample:
                    diagnostics.append(
                        FilterDiagnostic(
                            code=active_cfg.diag("missing_atrim"),
                            severity="error",
                            message="aresample requires a preceding atrim in this chain.",
                            chain_index=idx,
                            detail=",".join(filters),
                        )
                    )
                else:
                    diagnostics.append(
                        FilterDiagnostic(
                            code=active_cfg.diag("aresample_without_atrim"),
                            severity="warning",
                            message="aresample present without preceding atrim or exempt generator.",
                            chain_index=idx,
                            detail=",".join(filters),
                        )
                    )

    has_error = any(d.severity == "error" for d in diagnostics)
    return FilterValidationResult(
        valid=not has_error,
        diagnostics=tuple(diagnostics),
        chain_count=len(chains),
        audio_chain_count=audio_chain_count,
    )


def _align_even(value: int, even_div: int) -> int:
    return max(even_div, (value // even_div) * even_div)


def _validate_window(start_sec: float, end_sec: float, cfg: MediaPrimitivesConfig) -> tuple[float, float]:
    if isinstance(start_sec, bool) or not isinstance(start_sec, (int, float)):
        raise FilterGraphError(f"{cfg.diag('invalid_timestamp')}: start_sec must be numeric")
    if isinstance(end_sec, bool) or not isinstance(end_sec, (int, float)):
        raise FilterGraphError(f"{cfg.diag('invalid_timestamp')}: end_sec must be numeric")
    start_f = float(start_sec)
    end_f = float(end_sec)
    if not (math.isfinite(start_f) and math.isfinite(end_f)):
        raise FilterGraphError(f"{cfg.diag('invalid_timestamp')}: timestamps must be finite")
    if start_f < 0.0 or end_f <= start_f:
        raise FilterGraphError(
            f"{cfg.diag('invalid_timestamp')}: require 0.0 <= start_sec < end_sec"
        )
    precision = int(cfg.const("time_precision"))
    return round(start_f, precision), round(end_f, precision)


def build_vertical_clip_filtergraph(
    *,
    start_sec: float,
    end_sec: float,
    layout_mode: str = "dual_region_vertical",
    ass_path: str | Path | None = None,
    dual_top_ratio: float | None = None,
    include_audio: bool = True,
    input_video_index: int = 0,
    input_audio_index: int = 0,
    resolve_ass_path: bool = True,
    cfg: MediaPrimitivesConfig | None = None,
) -> dict[str, Any]:
    """Build and validate a safe vertical clip filtergraph with optional ASS burn-in."""
    active_cfg = cfg or load_config()
    allowed_layouts = set(active_cfg.const("allowed_layout_modes"))
    if layout_mode not in allowed_layouts:
        raise FilterGraphError(
            f"{active_cfg.diag('unsupported_layout')}: '{layout_mode}'; allowed={sorted(allowed_layouts)}"
        )

    start_r, end_r = _validate_window(start_sec, end_sec, active_cfg)
    width = active_cfg.get_int("target_width_px")
    height = active_cfg.get_int("target_height_px")
    fps = active_cfg.get_int("target_fps")
    sr = active_cfg.get_int("audio_sample_rate_hz")
    clayout = active_cfg.channel_layout()
    sfmt = str(active_cfg.const("audio_sample_fmt"))
    pix_fmt = str(active_cfg.const("pixel_format"))
    flags = str(active_cfg.const("scale_flags"))
    pad_color = str(active_cfg.const("pad_color"))
    sar = int(active_cfg.const("sar_value"))
    half = float(active_cfg.const("half_ratio"))
    even_div = int(active_cfg.const("even_divisor"))
    split_count = int(active_cfg.const("split_count"))
    pad_enabled = active_cfg.get_bool("pad_color_enabled")
    specs = active_cfg.const("filter_specs")

    v_base = str(specs["video_base_label"])
    v_sub = str(specs["video_sub_label"])
    a_out = str(specs["audio_out_label"])
    trim_name = str(specs["trim_filter_name"])
    setpts_name = str(specs["setpts_filter_name"])
    atrim_name = str(specs["atrim_filter_name"])
    asetpts_name = str(specs["asetpts_filter_name"])
    aresample_name = str(specs["aresample_filter_name"])

    filter_parts: list[str] = []
    if layout_mode == "full_vertical_crop":
        filter_parts.append(
            f"[{input_video_index}:v]"
            f"{trim_name}=start={start_r}:end={end_r},{setpts_name}=PTS-STARTPTS,"
            f"fps=fps={fps},"
            f"scale=w={width}:h={height}:force_original_aspect_ratio=increase:flags={flags},"
            f"crop=w={width}:h={height}:x='(iw-ow)*{half}':y='(ih-oh)*{half}',"
            f"setsar={sar},format={pix_fmt}[{v_base}]"
        )
        regions = [{"role": "primary", "rect_px": [0, 0, width, height]}]
    else:
        ratio = active_cfg.get_float("dual_top_ratio") if dual_top_ratio is None else float(dual_top_ratio)
        if not math.isfinite(ratio) or ratio <= 0.0 or ratio >= 1.0:
            raise FilterGraphError("dual_top_ratio must be strictly between 0.0 and 1.0")
        top_h = _align_even(int(round(height * ratio)), even_div)
        bottom_h = height - top_h
        if bottom_h <= 0:
            raise FilterGraphError("Computed bottom_h must be positive")
        top_in = str(specs["top_in_label"])
        bot_in = str(specs["bot_in_label"])
        top_out = str(specs["top_out_label"])
        bot_out = str(specs["bot_out_label"])
        stacked = str(specs["stacked_label"])
        filter_parts.append(
            f"[{input_video_index}:v]"
            f"{trim_name}=start={start_r}:end={end_r},{setpts_name}=PTS-STARTPTS,"
            f"fps=fps={fps},split={split_count}[{top_in}][{bot_in}]"
        )
        filter_parts.append(
            f"[{top_in}]"
            f"scale=w={width}:h={top_h}:force_original_aspect_ratio=increase:flags={flags},"
            f"crop=w={width}:h={top_h}:x='(iw-ow)*{half}':y='0',"
            f"setsar={sar},format={pix_fmt}[{top_out}]"
        )
        filter_parts.append(
            f"[{bot_in}]"
            f"scale=w={width}:h={bottom_h}:force_original_aspect_ratio=increase:flags={flags},"
            f"crop=w={width}:h={bottom_h}:x='(iw-ow)*{half}':y='(ih-oh)*{half}',"
            f"setsar={sar},format={pix_fmt}[{bot_out}]"
        )
        if pad_enabled:
            filter_parts.append(f"[{top_out}][{bot_out}]vstack=inputs={split_count}[{stacked}]")
            filter_parts.append(
                f"[{stacked}]pad=w={width}:h={height}:x=0:y=0:color={pad_color},"
                f"setsar={sar},format={pix_fmt}[{v_base}]"
            )
        else:
            filter_parts.append(
                f"[{top_out}][{bot_out}]vstack=inputs={split_count},"
                f"setsar={sar},format={pix_fmt}[{v_base}]"
            )
        regions = [
            {"role": "secondary_inset", "rect_px": [0, 0, width, top_h]},
            {"role": "primary_action", "rect_px": [0, top_h, width, bottom_h]},
        ]

    curr_v = v_base
    ass_expr: str | None = None
    if ass_path is not None:
        ass_expr = build_ass_filter_expr(ass_path, resolve=resolve_ass_path, cfg=active_cfg)
        filter_parts.append(f"[{curr_v}]{ass_expr}[{v_sub}]")
        curr_v = v_sub

    audio_label: str | None = None
    if include_audio:
        filter_parts.append(
            f"[{input_audio_index}:a]"
            f"{atrim_name}=start={start_r}:end={end_r},{asetpts_name}=PTS-STARTPTS,"
            f"{aresample_name}={sr},"
            f"aformat=sample_fmts={sfmt}:channel_layouts={clayout}[{a_out}]"
        )
        audio_label = a_out

    graph = ";".join(filter_parts)
    validation = validate_filtergraph(
        graph,
        require_atrim_with_aresample=include_audio,
        cfg=active_cfg,
    )
    if not validation.valid:
        codes = ", ".join(d.code for d in validation.diagnostics)
        raise FilterGraphError(f"Generated filtergraph failed validation: {codes}")

    return {
        "filter_complex": graph,
        "video_label": curr_v,
        "audio_label": audio_label,
        "layout_mode": layout_mode,
        "canvas_px": [width, height],
        "regions": regions,
        "start_sec": start_r,
        "end_sec": end_r,
        "ass_filter_expr": ass_expr,
        "validation": validation.to_dict(),
    }
