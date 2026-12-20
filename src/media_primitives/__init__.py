"""Public exports for media-primitives."""

from .clip_compiler import PlanCompileError, compile_clip_plan, normalize_caption_text
from .ffmpeg_escape import (
    EscapeError,
    build_ass_filter_expr,
    escape_filter_path,
    quote_filter_option,
    run_ffmpeg_escape_smoke_test,
)
from .filter_checks import (
    FilterDiagnostic,
    FilterGraphError,
    FilterValidationResult,
    build_vertical_clip_filtergraph,
    validate_filtergraph,
)
from .grid_runtime import GridError, MediaPrimitivesConfig, default_grid_path, load_config

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "EscapeError",
    "FilterDiagnostic",
    "FilterGraphError",
    "FilterValidationResult",
    "GridError",
    "MediaPrimitivesConfig",
    "PlanCompileError",
    "build_ass_filter_expr",
    "build_vertical_clip_filtergraph",
    "compile_clip_plan",
    "default_grid_path",
    "escape_filter_path",
    "load_config",
    "normalize_caption_text",
    "quote_filter_option",
    "run_ffmpeg_escape_smoke_test",
    "validate_filtergraph",
]
