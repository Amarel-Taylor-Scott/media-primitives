"""Unit, live-FFmpeg smoke, end-to-end compilation, and conformance tests for media-primitives."""

from __future__ import annotations

import ast
import json
import math
import shutil
import sys
from pathlib import Path

import pytest

from media_primitives import (
    EscapeError,
    FilterGraphError,
    GridError,
    PlanCompileError,
    build_ass_filter_expr,
    build_vertical_clip_filtergraph,
    compile_clip_plan,
    escape_filter_path,
    load_config,
    normalize_caption_text,
    quote_filter_option,
    run_ffmpeg_escape_smoke_test,
    validate_filtergraph,
)
from media_primitives.cli import main as cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src" / "media_primitives"
CONFIG_FILE = REPO_ROOT / "config" / "media_primitives_grid.json"


def _sample_stream_plan(
    *,
    rights: dict,
    clips: list[dict] | None = None,
    auto_publish: bool = False,
    approval_required: bool = True,
) -> dict:
    default_clips = [
        {
            "clip_id": "clip_001",
            "source_uri": "/tmp/sample_source.mp4",
            "start_sec": 12.5,
            "end_sec": 27.5,
            "duration_sec": 15.0,
            "peak_sec": 20.0,
            "fused_score": 3.4,
            "components": {"chat": 1.2, "audio": 1.0, "visual": 0.9, "hook": 0.3},
            "matched_hooks": ["escape", "twist"],
            "caption_text": "Straße\x00 \u202eمرحبا!   日本語、",
            "layout": {
                "layout_mode": "dual_region_vertical",
                "canvas_px": [1080, 1920],
                "regions": [
                    {"role": "secondary_inset", "rect_px": [0, 0, 1080, 672]},
                    {"role": "primary_action", "rect_px": [0, 672, 1080, 1248]},
                ],
            },
            "rights_mode": rights.get("rights_mode", ""),
            "rights_proof_ref": rights.get("proof_ref", ""),
            "attribution_required": rights.get("attribution_required", False),
            "scheduler_draft": {
                "draft_only": True,
                "approval_required_before_post": approval_required,
                "auto_publish": auto_publish,
                "ad_monetization_risk": rights.get("ad_monetization_risk", "low"),
            },
            "plan_sha256_prefix": "0123456789abcdef",
        }
    ]
    return {
        "schema_id": "universal.stream_clip_plan.v1",
        "grid_schema_id": "universal.stream_highlight_planner_grid.v1",
        "regime": "default",
        "session_id": "sess_test_001",
        "source_uri": "/tmp/sample_source.mp4",
        "rights": rights,
        "clip_count": len(clips if clips is not None else default_clips),
        "approval_required_before_post": approval_required,
        "auto_publish": auto_publish,
        "clips": clips if clips is not None else default_clips,
        "plan_sha256_prefix": "fedcba9876543210",
    }


def _reference_two_pass_escape(raw: str) -> str:
    level1 = raw.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
    return (
        level1.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace(":", "\\:")
        .replace(",", "\\,")
        .replace(";", "\\;")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def test_grid_regimes_and_constraints() -> None:
    cfg_default = load_config()
    cfg_hq = load_config(regime="high_quality")
    assert cfg_default.schema_id == "universal.media_primitives_grid.v1"
    assert cfg_default.get_int("target_fps") == 30
    assert cfg_hq.get_int("target_fps") == 60
    assert cfg_hq.get_int("video_crf") < cfg_default.get_int("video_crf")
    assert cfg_hq.get_int("audio_bitrate_kbps") > cfg_default.get_int("audio_bitrate_kbps")
    with pytest.raises(GridError, match="Unknown regime"):
        load_config(regime="missing_regime")
    with pytest.raises(GridError, match="out of bounds"):
        load_config(overrides={"target_fps": 5})
    with pytest.raises(GridError, match="even_divisor"):
        load_config(overrides={"target_width_px": 1081})


def test_two_pass_escaper_matches_verified_rule() -> None:
    sample = "/tmp/it's,test[1];a:b\\dir.ass"
    expected = _reference_two_pass_escape(sample)
    assert escape_filter_path(sample, resolve=False) == expected
    expr = build_ass_filter_expr(sample, resolve=False)
    assert expr == f"ass=filename={expected}"
    assert quote_filter_option("it's a:test,value") == "'it'\\''s a:test,value'"
    with pytest.raises(EscapeError):
        escape_filter_path("", resolve=False)
    with pytest.raises(EscapeError):
        escape_filter_path("bad\x00.ass", resolve=False)


def test_live_ffmpeg_escape_smoke_in_tmp() -> None:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg binary not available on PATH")
    res = run_ffmpeg_escape_smoke_test(require_ffmpeg=True)
    assert res["passed"] is True, json.dumps(res, indent=2)
    assert res["returncode"] == 0
    assert res["test_filename"] == "it's,test[1];a:b.ass"
    assert res["output_bytes"] > 0
    assert isinstance(res["argv"], list)


def test_filtergraph_validation_ordering_and_escaped_paths() -> None:
    good = (
        "[0:a]atrim=start=1.0:end=5.0,asetpts=PTS-STARTPTS,"
        "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a_out]"
    )
    res_good = validate_filtergraph(good, require_atrim_with_aresample=True)
    assert res_good.valid is True
    assert res_good.audio_chain_count == 1
    assert len(res_good.diagnostics) == 0

    bad_order = (
        "[0:a]aresample=48000,atrim=start=1.0:end=5.0,asetpts=PTS-STARTPTS[a_out]"
    )
    res_bad = validate_filtergraph(bad_order)
    assert res_bad.valid is False
    assert any(d.code == "ERR_ARESAMPLE_BEFORE_ATRIM" for d in res_bad.diagnostics)

    missing_asetpts = "[0:a]atrim=start=1.0:end=5.0,aresample=48000[a_out]"
    res_asetpts = validate_filtergraph(missing_asetpts)
    assert res_asetpts.valid is False
    assert any(d.code == "ERR_ATRIM_MISSING_ASETPTS" for d in res_asetpts.diagnostics)

    exempt_loudnorm = "[a_mix]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[a_out]"
    assert validate_filtergraph(exempt_loudnorm, require_atrim_with_aresample=True).valid is True

    strict_missing = "[0:a]aresample=48000[a_out]"
    assert validate_filtergraph(strict_missing, require_atrim_with_aresample=True).valid is False
    assert any(
        d.code == "ERR_MISSING_ATRIM"
        for d in validate_filtergraph(strict_missing, require_atrim_with_aresample=True).diagnostics
    )

    unbalanced = "[0:v]scale=1080:1920[v_out"
    res_unbal = validate_filtergraph(unbalanced)
    assert res_unbal.valid is False
    assert any(d.code == "ERR_UNBALANCED_BRACKETS" for d in res_unbal.diagnostics)

    assert validate_filtergraph("   ").valid is False


def test_vertical_layout_builders_and_ass_wiring() -> None:
    ass_path = "/tmp/it's,test[1];a:b.ass"
    dual = build_vertical_clip_filtergraph(
        start_sec=2.0,
        end_sec=10.5,
        layout_mode="dual_region_vertical",
        ass_path=ass_path,
        resolve_ass_path=False,
    )
    assert dual["validation"]["valid"] is True
    assert dual["canvas_px"] == [1080, 1920]
    assert len(dual["regions"]) == 2
    assert dual["regions"][0]["rect_px"][3] + dual["regions"][1]["rect_px"][3] == 1920
    assert dual["ass_filter_expr"] == build_ass_filter_expr(ass_path, resolve=False)
    assert "atrim=start=2.0:end=10.5,asetpts=PTS-STARTPTS,aresample=48000" in dual["filter_complex"]
    assert dual["video_label"] == "v_sub"

    full = build_vertical_clip_filtergraph(
        start_sec=0.0,
        end_sec=5.0,
        layout_mode="full_vertical_crop",
        include_audio=False,
    )
    assert full["validation"]["valid"] is True
    assert len(full["regions"]) == 1
    assert full["audio_label"] is None

    with pytest.raises(FilterGraphError, match="ERR_UNSUPPORTED_LAYOUT"):
        build_vertical_clip_filtergraph(start_sec=0.0, end_sec=5.0, layout_mode="unknown_mode")
    with pytest.raises(FilterGraphError, match="ERR_INVALID_TIMESTAMP"):
        build_vertical_clip_filtergraph(start_sec=5.0, end_sec=5.0)


def test_compile_owned_original_and_bounty_campaign_and_unicode() -> None:
    owned_plan = _sample_stream_plan(
        rights={
            "allowed_to_clip": True,
            "rights_mode": "owned_original",
            "proof_ref": "",
            "attribution_required": False,
            "has_transformative_commentary": False,
            "ad_monetization_risk": "low",
            "reasons": [],
        }
    )
    owned_bundle = compile_clip_plan(
        owned_plan,
        output_dir="/tmp/out_drafts",
        ass_paths_by_clip_id={"clip_001": "/tmp/it's,test[1];a:b.ass"},
        resolve_ass_paths=False,
    )
    assert owned_bundle["schema_id"] == "universal.draft_publish_bundle.v1"
    assert owned_bundle["draft_only"] is True
    assert owned_bundle["approval_required_before_post"] is True
    assert owned_bundle["auto_publish"] is False
    assert owned_bundle["ad_monetization_risk"] == "low"
    assert owned_bundle["draft_job_count"] == 1
    job = owned_bundle["draft_jobs"][0]
    assert isinstance(job["ffmpeg_argv"], list)
    assert job["ffmpeg_argv"][0] == "ffmpeg"
    assert job["caption_text_hint"] == "Straße مرحبا! 日本語、"
    assert job["draft_scheduler_envelope"]["draft_only"] is True
    assert job["draft_scheduler_envelope"]["approval_required_before_post"] is True
    assert job["draft_scheduler_envelope"]["auto_publish"] is False
    assert len(job["job_sha256"]) == 64
    assert len(owned_bundle["bundle_sha256"]) == 64

    # Bounty campaign without commentary propagates high_reused_content_review_risk
    bounty_plan = _sample_stream_plan(
        rights={
            "allowed": True,
            "rights_mode": "bounty_campaign",
            "proof_ref": "bounty_ref_2026_99",
            "attribution_required": True,
            "has_transformative_commentary": False,
            "ad_monetization_risk": "high_reused_content_review_risk",
            "reasons": ["add_original_voiceover_or_analysis_for_ad_monetization"],
        }
    )
    bounty_bundle = compile_clip_plan(bounty_plan)
    assert bounty_bundle["ad_monetization_risk"] == "high_reused_content_review_risk"
    b_job = bounty_bundle["draft_jobs"][0]
    assert b_job["ad_monetization_risk"] == "high_reused_content_review_risk"
    assert b_job["draft_scheduler_envelope"]["ad_monetization_risk"] == "high_reused_content_review_risk"
    assert b_job["rights_proof_ref"] == "bounty_ref_2026_99"
    assert b_job["attribution_required"] is True

    # Non-Latin Unicode normalization helper checks
    assert normalize_caption_text("ＡＢＣ\x07 Straße\u202e مرحبا! 日本語、") == "ABC Straße مرحبا! 日本語、"


def test_compile_fail_closed_rejections() -> None:
    good_rights = {
        "allowed": True,
        "rights_mode": "owned_original",
        "proof_ref": "",
        "ad_monetization_risk": "low",
    }
    with pytest.raises(PlanCompileError, match="ERR_AUTO_PUBLISH_FORBIDDEN"):
        compile_clip_plan(_sample_stream_plan(rights=good_rights, auto_publish=True))

    with pytest.raises(PlanCompileError, match="ERR_APPROVAL_REQUIRED"):
        compile_clip_plan(_sample_stream_plan(rights=good_rights, approval_required=False))

    no_rights = _sample_stream_plan(rights=good_rights)
    del no_rights["rights"]
    with pytest.raises(PlanCompileError, match="ERR_RIGHTS_MISSING_OR_DENIED"):
        compile_clip_plan(no_rights)

    denied_rights = _sample_stream_plan(
        rights={"allowed": False, "rights_mode": "owned_original"}
    )
    with pytest.raises(PlanCompileError, match="ERR_RIGHTS_MISSING_OR_DENIED"):
        compile_clip_plan(denied_rights)

    conflicting_rights = _sample_stream_plan(
        rights={"allowed": True, "allowed_to_clip": False, "rights_mode": "owned_original"}
    )
    with pytest.raises(PlanCompileError, match="ERR_RIGHTS_MISSING_OR_DENIED"):
        compile_clip_plan(conflicting_rights)

    missing_proof = _sample_stream_plan(
        rights={"allowed": True, "rights_mode": "bounty_campaign", "proof_ref": "x"}
    )
    with pytest.raises(PlanCompileError, match="ERR_MISSING_PROOF_REF"):
        compile_clip_plan(missing_proof)

    disallowed_mode = _sample_stream_plan(
        rights={"allowed": True, "rights_mode": "unverified_third_party"}
    )
    with pytest.raises(PlanCompileError, match="ERR_RIGHTS_MODE_DISALLOWED"):
        compile_clip_plan(disallowed_mode)

    for bad_start, bad_end in [(10.0, 10.0), (12.0, 8.0), (-1.0, 5.0), (math.nan, 5.0), (1.0, math.inf)]:
        bad_plan = _sample_stream_plan(rights=good_rights)
        bad_plan["clips"][0]["start_sec"] = bad_start
        bad_plan["clips"][0]["end_sec"] = bad_end
        with pytest.raises(PlanCompileError, match="ERR_INVALID_TIMESTAMP"):
            compile_clip_plan(bad_plan)


def test_cli_subcommands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["escape-path", "/tmp/it's,test[1];a:b.ass", "--no-resolve", "--format", "text"]) == 0
    escaped_out = capsys.readouterr().out.strip()
    assert escaped_out == _reference_two_pass_escape("/tmp/it's,test[1];a:b.ass")

    good_graph = "[0:a]atrim=start=0:end=2,asetpts=PTS-STARTPTS,aresample=48000[a]"
    assert cli_main(["validate-graph", good_graph, "--format", "text"]) == 0
    assert "VALID" in capsys.readouterr().out

    bad_graph = "[0:a]aresample=48000,atrim=start=0:end=2,asetpts=PTS-STARTPTS[a]"
    assert cli_main(["validate-graph", bad_graph]) == 1
    bad_json = json.loads(capsys.readouterr().out)
    assert bad_json["valid"] is False

    plan_file = tmp_path / "plan.json"
    out_file = tmp_path / "bundle.json"
    plan_file.write_text(
        json.dumps(
            _sample_stream_plan(
                rights={
                    "allowed_to_clip": True,
                    "rights_mode": "owned_original",
                    "ad_monetization_risk": "low",
                }
            )
        ),
        encoding="utf-8",
    )
    assert cli_main(["compile-plan", str(plan_file), "--out", str(out_file), "--format", "text"]) == 0
    assert "COMPILED" in capsys.readouterr().out
    assert json.loads(out_file.read_text(encoding="utf-8"))["draft_only"] is True

    assert cli_main(["grid-status", "--regime", "high_quality", "--format", "text"]) == 0
    assert "regime=high_quality" in capsys.readouterr().out


def test_zero_magic_literals_stdlib_domain_agnostic_and_no_em_dash() -> None:
    cfg = load_config()
    allowed_nums = set(cfg.const("allowed_numeric_literals"))
    forbidden_tokens = [str(t).lower() for t in cfg.conformance["forbidden_domain_tokens"]]
    stdlib = set(sys.stdlib_module_names) | {"media_primitives"}

    for py_file in sorted(SRC_DIR.glob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        assert "\u2014" not in text, f"em dash in {py_file.name}"
        tree = ast.parse(text, filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, (int, float))
                and not isinstance(node.value, bool)
            ):
                assert node.value in allowed_nums, (
                    f"Magic literal {node.value!r} in {py_file.name}:{node.lineno}"
                )
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] in stdlib, (
                        f"Non-stdlib import '{alias.name}' in {py_file.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                assert node.module.split(".")[0] in stdlib, (
                    f"Non-stdlib import '{node.module}' in {py_file.name}"
                )
            if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
                low_name = node.name.lower()
                for tok in forbidden_tokens:
                    assert tok not in low_name, (
                        f"Domain token '{tok}' in {py_file.name}:{node.name}"
                    )
        for tok in forbidden_tokens:
            assert tok not in py_file.name.lower(), f"Domain token '{tok}' in filename {py_file.name}"

    raw_cfg = CONFIG_FILE.read_text(encoding="utf-8")
    assert "\u2014" not in raw_cfg, "em dash in config JSON"
    cfg_json = json.loads(raw_cfg)
    assert "forbidden_domain_tokens" in cfg_json["conformance"]
    for tok in forbidden_tokens:
        assert tok not in cfg_json["schema_id"].lower()
        for sid in cfg_json["constants"]["schema_ids"].values():
            assert tok not in str(sid).lower()

    for doc in ("README.md", "SKILL.md", "pyproject.toml"):
        assert "\u2014" not in (REPO_ROOT / doc).read_text(encoding="utf-8"), f"em dash in {doc}"
    assert "\u2014" not in Path(__file__).read_text(encoding="utf-8"), "em dash in test file"
