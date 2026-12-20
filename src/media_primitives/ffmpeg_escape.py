"""FFmpeg two-pass unquoted filtergraph path escaper, option quoter, and smoke tester."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .grid_runtime import MediaPrimitivesConfig, load_config


class EscapeError(ValueError):
    """Raised when FFmpeg path escaping or option quoting inputs are invalid."""


def _apply_rules(text: str, rules: list[list[str]]) -> str:
    out = text
    for pair in rules:
        src, dst = str(pair[0]), str(pair[1])
        out = out.replace(src, dst)
    return out


def escape_filter_path(
    path: str | Path,
    *,
    resolve: bool = True,
    cfg: MediaPrimitivesConfig | None = None,
) -> str:
    """Apply live-verified two-pass FFmpeg filtergraph escaping for unquoted filename= paths."""
    active_cfg = cfg or load_config()
    raw = str(Path(path).resolve()) if resolve else str(path)
    if not raw or "\x00" in raw:
        raise EscapeError("Filter path must be non-empty and contain no NUL bytes")
    matrix = active_cfg.const("escape_matrix")
    level1 = _apply_rules(raw, matrix["level1"])
    return _apply_rules(level1, matrix["level2"])


def quote_filter_option(
    value: str,
    *,
    cfg: MediaPrimitivesConfig | None = None,
) -> str:
    """Wrap an FFmpeg filter option value in single quotes with safe inner-quote escaping."""
    active_cfg = cfg or load_config()
    if not isinstance(value, str) or "\x00" in value:
        raise EscapeError("Filter option value must be a string without NUL bytes")
    replacement = str(active_cfg.const("escape_matrix")["option_single_quote_escape"])
    escaped = value.replace("'", replacement)
    return f"'{escaped}'"


def build_ass_filter_expr(
    ass_path: str | Path,
    *,
    resolve: bool = True,
    cfg: MediaPrimitivesConfig | None = None,
) -> str:
    """Build an FFmpeg subtitle burn-in filter expression using two-pass path escaping."""
    active_cfg = cfg or load_config()
    sub_filter = str(active_cfg.const("subtitle_filter_name"))
    escaped = escape_filter_path(ass_path, resolve=resolve, cfg=active_cfg)
    return f"{sub_filter}=filename={escaped}"


def _build_smoke_ass_content(cfg: MediaPrimitivesConfig) -> str:
    specs = cfg.const("filter_specs")
    canvas = specs["smoke_canvas"]
    ass_cfg = specs["smoke_ass"]
    width = int(canvas["width_px"])
    height = int(canvas["height_px"])
    text = str(canvas["sample_text"])
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        (
            f"Style: Default,{ass_cfg['font_name']},{ass_cfg['font_size']},"
            f"{ass_cfg['primary_colour']},{ass_cfg['secondary_colour']},"
            f"{ass_cfg['outline_colour']},{ass_cfg['back_colour']},"
            f"0,0,0,0,100,100,0,0,1,1,0,{ass_cfg['alignment']},"
            f"{ass_cfg['margin_px']},{ass_cfg['margin_px']},{ass_cfg['margin_px']},1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        f"Dialogue: 0,{ass_cfg['start_timestamp']},{ass_cfg['end_timestamp']},Default,,0,0,0,,{text}",
    ]
    return "\n".join(lines) + "\n"


def run_ffmpeg_escape_smoke_test(
    *,
    ffmpeg_bin: str | None = None,
    require_ffmpeg: bool = False,
    cfg: MediaPrimitivesConfig | None = None,
) -> dict[str, Any]:
    """Run a tiny synthetic FFmpeg smoke test with metacharacters in the ASS path."""
    active_cfg = cfg or load_config()
    bin_name = ffmpeg_bin or str(active_cfg.const("ffmpeg_bin"))
    resolved_bin = shutil.which(bin_name)
    if not resolved_bin:
        if require_ffmpeg:
            raise FileNotFoundError(f"Required FFmpeg binary not found: {bin_name}")
        return {
            "passed": False,
            "skipped": True,
            "reason": "ffmpeg_not_found",
            "ffmpeg_bin": bin_name,
        }

    specs = active_cfg.const("filter_specs")
    canvas = specs["smoke_canvas"]
    tmp_root = str(specs["smoke_tmp_dir"])
    dir_arg = tmp_root if Path(tmp_root).is_dir() else None
    prefix = str(specs["smoke_dir_prefix"])
    timeout_sec = active_cfg.get_int("smoke_timeout_sec")
    tail_chars = int(active_cfg.const("stderr_tail_chars"))

    with tempfile.TemporaryDirectory(prefix=prefix, dir=dir_arg) as tmp_dir:
        tmp_path = Path(tmp_dir)
        ass_path = tmp_path / str(canvas["test_filename"])
        out_path = tmp_path / str(canvas["output_name"])
        ass_path.write_text(_build_smoke_ass_content(active_cfg), encoding="utf-8")

        escaped_path = escape_filter_path(ass_path, resolve=True, cfg=active_cfg)
        filter_expr = build_ass_filter_expr(ass_path, resolve=True, cfg=active_cfg)
        color_spec = (
            f"color=c={canvas['color']}:s={canvas['width_px']}x{canvas['height_px']}"
            f":r={canvas['fps']}:d={canvas['duration_sec']}"
        )
        audio_spec = (
            f"anullsrc=channel_layout={canvas['channel_layout']}"
            f":sample_rate={canvas['sample_rate_hz']}"
        )
        argv = [
            resolved_bin,
            "-hide_banner",
            "-y",
            "-f",
            "lavfi",
            "-i",
            color_spec,
            "-f",
            "lavfi",
            "-i",
            audio_spec,
            "-t",
            str(canvas["duration_sec"]),
            "-vf",
            filter_expr,
            "-c:v",
            str(canvas["video_codec"]),
            "-preset",
            str(canvas["preset"]),
            "-pix_fmt",
            str(canvas["pixel_format"]),
            "-c:a",
            str(canvas["audio_codec"]),
            "-shortest",
            str(out_path),
        ]
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        out_bytes = out_path.stat().st_size if out_path.is_file() else 0
        passed = proc.returncode == 0 and out_bytes > 0
        return {
            "passed": passed,
            "skipped": False,
            "returncode": proc.returncode,
            "ffmpeg_bin": resolved_bin,
            "test_filename": str(canvas["test_filename"]),
            "escaped_path": escaped_path,
            "filter_expr": filter_expr,
            "output_bytes": out_bytes,
            "argv": argv,
            "stderr_tail": proc.stderr[-tail_chars:],
        }
