"""Command-line interface for media-primitives."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .clip_compiler import PlanCompileError, compile_clip_plan
from .ffmpeg_escape import (
    EscapeError,
    build_ass_filter_expr,
    escape_filter_path,
    quote_filter_option,
    run_ffmpeg_escape_smoke_test,
)
from .filter_checks import validate_filtergraph
from .grid_runtime import GridError, load_config


def _dump_json(payload: object, indent: int) -> str:
    return json.dumps(payload, indent=indent, ensure_ascii=False)


def _add_grid_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--grid", default=None, help="Optional override path to grid JSON.")
    parser.add_argument("--regime", default=None, help="Configuration regime (default, high_quality).")
    parser.add_argument("--format", choices=("json", "text"), default="json", dest="out_format")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="media-primitives",
        description="Pure-stdlib FFmpeg escaping, filtergraph checks, and draft-only clip plan compiler.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_esc = sub.add_parser("escape-path", help="Escape a path for FFmpeg filtergraph use.")
    p_esc.add_argument("path", help="Input file path or option string.")
    p_esc.add_argument("--no-resolve", action="store_true", help="Do not resolve path against cwd.")
    p_esc.add_argument("--ass-filter", action="store_true", help="Emit ass=filename=<escaped> expression.")
    p_esc.add_argument("--quote-option", action="store_true", help="Single-quote as a filter option value.")
    _add_grid_args(p_esc)

    p_val = sub.add_parser("validate-graph", help="Validate filtergraph bracket balance and atrim ordering.")
    p_val.add_argument("graph", help="Filtergraph string or path when --file is set.")
    p_val.add_argument("--file", action="store_true", dest="from_file", help="Read filtergraph from file path.")
    p_val.add_argument(
        "--require-atrim",
        action="store_true",
        help="Treat aresample without preceding atrim (or exempt source) as an error.",
    )
    _add_grid_args(p_val)

    p_comp = sub.add_parser("compile-plan", help="Compile universal.stream_clip_plan.v1 to draft bundle.")
    p_comp.add_argument("plan_path", help="Path to stream clip plan JSON file.")
    p_comp.add_argument("--out", default=None, help="Optional output path for compiled bundle JSON.")
    p_comp.add_argument("--output-dir", default=None, help="Directory prefix for dry-run MP4 output paths.")
    p_comp.add_argument("--ass-map", default=None, help="Optional JSON mapping clip_id -> .ass path.")
    p_comp.add_argument("--no-audio", action="store_true", help="Omit audio trim/resample chain.")
    p_comp.add_argument("--resolve-ass-paths", action="store_true", help="Resolve ASS paths before escaping.")
    _add_grid_args(p_comp)

    p_smoke = sub.add_parser("smoke-test", help="Run synthetic FFmpeg metacharacter ASS smoke test.")
    p_smoke.add_argument("--ffmpeg-bin", default=None, help="Optional FFmpeg executable name or path.")
    p_smoke.add_argument("--require-ffmpeg", action="store_true", help="Fail if FFmpeg binary is absent.")
    _add_grid_args(p_smoke)

    p_grid = sub.add_parser("grid-status", help="Inspect resolved configuration settings grid.")
    _add_grid_args(p_grid)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        cfg = load_config(grid_path=args.grid, regime=args.regime)
        indent = cfg.get_int("json_indent")

        if args.command == "escape-path":
            if args.quote_option:
                value = quote_filter_option(args.path, cfg=cfg)
                mode = "quote_option"
            elif args.ass_filter:
                value = build_ass_filter_expr(args.path, resolve=not args.no_resolve, cfg=cfg)
                mode = "ass_filter"
            else:
                value = escape_filter_path(args.path, resolve=not args.no_resolve, cfg=cfg)
                mode = "filter_path"
            if args.out_format == "text":
                print(value)
            else:
                print(_dump_json({"mode": mode, "input": args.path, "output": value}, indent))
            return 0

        if args.command == "validate-graph":
            graph_text = (
                Path(args.graph).read_text(encoding="utf-8") if args.from_file else str(args.graph)
            )
            result = validate_filtergraph(
                graph_text,
                require_atrim_with_aresample=bool(args.require_atrim),
                cfg=cfg,
            )
            if args.out_format == "text":
                status = "VALID" if result.valid else "INVALID"
                print(f"{status} chains={result.chain_count} audio_chains={result.audio_chain_count}")
                for d in result.diagnostics:
                    print(f"[{d.severity}] {d.code} chain={d.chain_index}: {d.message}")
            else:
                print(_dump_json(result.to_dict(), indent))
            return 0 if result.valid else 1

        if args.command == "compile-plan":
            plan_obj = json.loads(Path(args.plan_path).read_text(encoding="utf-8"))
            ass_map = (
                json.loads(Path(args.ass_map).read_text(encoding="utf-8"))
                if args.ass_map
                else None
            )
            bundle = compile_clip_plan(
                plan_obj,
                output_dir=args.output_dir,
                ass_paths_by_clip_id=ass_map,
                resolve_ass_paths=bool(args.resolve_ass_paths),
                include_audio=not bool(args.no_audio),
                cfg=cfg,
            )
            rendered = _dump_json(bundle, indent)
            if args.out:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(rendered + "\n", encoding="utf-8")
            if args.out_format == "text":
                print(
                    f"COMPILED jobs={bundle['draft_job_count']} "
                    f"risk={bundle['ad_monetization_risk']} "
                    f"sha={bundle['bundle_sha256_prefix']}"
                )
            else:
                print(rendered)
            return 0

        if args.command == "smoke-test":
            res = run_ffmpeg_escape_smoke_test(
                ffmpeg_bin=args.ffmpeg_bin,
                require_ffmpeg=bool(args.require_ffmpeg),
                cfg=cfg,
            )
            if args.out_format == "text":
                print(f"passed={res['passed']} skipped={res['skipped']}")
            else:
                print(_dump_json(res, indent))
            return 0 if res.get("passed") or res.get("skipped") else 1

        if args.command == "grid-status":
            data = cfg.to_dict()
            if args.out_format == "text":
                print(f"schema={data['schema_id']} regime={data['regime']} gen={data['generation']}")
            else:
                print(_dump_json(data, indent))
            return 0

    except (GridError, EscapeError, PlanCompileError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 1
