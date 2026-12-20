"""Fail-closed compiler translating universal.stream_clip_plan.v1 into draft-only bundles."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path
from typing import Any

from .filter_checks import build_vertical_clip_filtergraph
from .grid_runtime import MediaPrimitivesConfig, load_config

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


class PlanCompileError(ValueError):
    """Raised when a clip plan fails fail-closed validation prior to compilation."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _sha256_pair(payload: dict[str, Any], prefix_chars: int) -> tuple[str, str]:
    canon = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()
    return digest, digest[:prefix_chars]


def normalize_caption_text(
    text: str,
    *,
    cfg: MediaPrimitivesConfig | None = None,
) -> str:
    """Normalize caption text via NFKC and strip control/bidi override characters."""
    active_cfg = cfg or load_config()
    uni_cfg = active_cfg.const("unicode")
    form = str(uni_cfg["normalization_form"])
    strip_cats = {str(c) for c in uni_cfg["strip_categories"]}
    strip_chars = {
        chr(int.from_bytes(bytes.fromhex(str(h)), "big"))
        for h in uni_cfg["strip_codepoints_hex"]
    }
    normalized = unicodedata.normalize(form, text)
    kept: list[str] = []
    for ch in normalized:
        if ch in strip_chars:
            continue
        cat = unicodedata.category(ch)
        if cat in strip_cats:
            continue
        kept.append(ch)
    return " ".join("".join(kept).split())


def _safe_clip_stem(clip_id: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", clip_id.strip()).strip("._-")
    return cleaned or "clip"


def _validate_numeric_window(
    clip: dict[str, Any],
    clip_idx: int,
    cfg: MediaPrimitivesConfig,
) -> tuple[float, float]:
    raw_start = clip.get("start_sec")
    raw_end = clip.get("end_sec")
    if isinstance(raw_start, bool) or not isinstance(raw_start, (int, float)):
        raise PlanCompileError(
            cfg.diag("invalid_timestamp"),
            f"clip[{clip_idx}].start_sec must be numeric",
        )
    if isinstance(raw_end, bool) or not isinstance(raw_end, (int, float)):
        raise PlanCompileError(
            cfg.diag("invalid_timestamp"),
            f"clip[{clip_idx}].end_sec must be numeric",
        )
    start_f = float(raw_start)
    end_f = float(raw_end)
    if not (math.isfinite(start_f) and math.isfinite(end_f)):
        raise PlanCompileError(
            cfg.diag("invalid_timestamp"),
            f"clip[{clip_idx}] timestamps must be finite",
        )
    if start_f < 0.0 or end_f <= start_f:
        raise PlanCompileError(
            cfg.diag("invalid_timestamp"),
            f"clip[{clip_idx}] requires 0.0 <= start_sec < end_sec (got {start_f}, {end_f})",
        )
    return start_f, end_f


def _validate_plan_rights(
    plan: dict[str, Any],
    cfg: MediaPrimitivesConfig,
) -> tuple[dict[str, Any], str, str, bool, str, list[str]]:
    rights = plan.get("rights")
    if not isinstance(rights, dict):
        raise PlanCompileError(
            cfg.diag("rights_missing_or_denied"),
            "plan.rights must be a JSON object",
        )

    has_allowed = "allowed" in rights
    has_allowed_to_clip = "allowed_to_clip" in rights
    if not has_allowed and not has_allowed_to_clip:
        raise PlanCompileError(
            cfg.diag("rights_missing_or_denied"),
            "plan.rights must specify allowed=true (or allowed_to_clip=true)",
        )
    if has_allowed and rights["allowed"] is not True:
        raise PlanCompileError(
            cfg.diag("rights_missing_or_denied"),
            "plan.rights.allowed must be strictly true",
        )
    if has_allowed_to_clip and rights["allowed_to_clip"] is not True:
        raise PlanCompileError(
            cfg.diag("rights_missing_or_denied"),
            "plan.rights.allowed_to_clip must be strictly true",
        )

    allowed_modes = set(cfg.const("allowed_rights_modes"))
    proof_required_modes = set(cfg.const("permission_proof_required_modes"))
    min_proof_chars = int(cfg.const("min_proof_ref_chars"))
    rights_mode = str(rights.get("rights_mode") or "").strip().lower()
    if rights_mode not in allowed_modes:
        raise PlanCompileError(
            cfg.diag("rights_mode_disallowed"),
            f"rights_mode '{rights_mode or 'missing'}' is not permitted",
        )

    proof_ref = str(rights.get("proof_ref") or "").strip()
    if rights_mode in proof_required_modes and len(proof_ref) < min_proof_chars:
        raise PlanCompileError(
            cfg.diag("missing_proof_ref"),
            f"rights_mode '{rights_mode}' requires proof_ref of at least {min_proof_chars} chars",
        )

    mon = cfg.const("monetization")
    low_mode = str(mon["low_risk_mode"])
    raw_risk = str(rights.get("ad_monetization_risk") or "").strip()
    has_commentary = bool(rights.get("has_transformative_commentary", False))
    if raw_risk:
        risk = raw_risk
    elif rights_mode == low_mode:
        risk = str(mon["low_risk_value"])
    elif not has_commentary:
        risk = str(mon["high_reused_risk_value"])
    else:
        risk = str(mon["medium_risk_value"])

    attribution_required = bool(rights.get("attribution_required", rights_mode != low_mode))
    raw_reasons = rights.get("reasons", [])
    reasons = [str(item) for item in raw_reasons] if isinstance(raw_reasons, list) else []
    return rights, rights_mode, proof_ref, attribution_required, risk, reasons


def _resolve_clip_risk(
    plan_risk: str,
    clip_rights_mode: str,
    clip_draft: dict[str, Any] | None,
    has_commentary: bool,
    cfg: MediaPrimitivesConfig,
) -> str:
    mon = cfg.const("monetization")
    high_risk = str(mon["high_reused_risk_value"])
    low_mode = str(mon["low_risk_mode"])
    clip_risk = str((clip_draft or {}).get("ad_monetization_risk") or "").strip()
    if clip_risk == high_risk or plan_risk == high_risk:
        return high_risk
    if clip_rights_mode != low_mode and not has_commentary:
        return high_risk
    return clip_risk or plan_risk or str(mon["unknown_risk_value"])


def _build_ffmpeg_argv(
    *,
    source_uri: str,
    filter_result: dict[str, Any],
    output_path: str,
    include_audio: bool,
    cfg: MediaPrimitivesConfig,
) -> list[str]:
    argv = [
        str(cfg.const("ffmpeg_bin")),
        "-hide_banner",
        "-y",
        "-i",
        source_uri,
        "-filter_complex",
        str(filter_result["filter_complex"]),
        "-map",
        f"[{filter_result['video_label']}]",
    ]
    if include_audio and filter_result["audio_label"] is not None:
        argv.extend(["-map", f"[{filter_result['audio_label']}]"])
    argv.extend(
        [
            "-c:v",
            str(cfg.const("video_codec")),
            "-preset",
            str(cfg.const("video_preset")),
            "-crf",
            str(cfg.get_int("video_crf")),
            "-pix_fmt",
            str(cfg.const("pixel_format")),
        ]
    )
    if include_audio and filter_result["audio_label"] is not None:
        argv.extend(
            [
                "-c:a",
                str(cfg.const("audio_codec")),
                "-b:a",
                f"{cfg.get_int('audio_bitrate_kbps')}k",
                "-ar",
                str(cfg.get_int("audio_sample_rate_hz")),
                "-ac",
                str(cfg.get_int("audio_channels")),
            ]
        )
    argv.extend(["-movflags", str(cfg.const("movflags_value")), output_path])
    return argv


def compile_clip_plan(
    plan: dict[str, Any],
    *,
    output_dir: str | Path | None = None,
    ass_paths_by_clip_id: dict[str, str | Path] | None = None,
    resolve_ass_paths: bool = False,
    include_audio: bool = True,
    cfg: MediaPrimitivesConfig | None = None,
) -> dict[str, Any]:
    """Validate universal.stream_clip_plan.v1 fail-closed and compile draft-only jobs."""
    active_cfg = cfg or load_config()
    schemas = active_cfg.const("schema_ids")
    expected_schema = str(schemas["input_plan"])
    bundle_schema = str(schemas["output_bundle"])
    envelope_schema = str(schemas["scheduler_envelope"])
    prefix_chars = int(active_cfg.const("sha256_prefix_chars"))
    proof_required_modes = set(active_cfg.const("permission_proof_required_modes"))
    allowed_modes = set(active_cfg.const("allowed_rights_modes"))
    min_proof_chars = int(active_cfg.const("min_proof_ref_chars"))
    container_ext = str(active_cfg.const("container_ext"))
    precision = int(active_cfg.const("time_precision"))

    if not isinstance(plan, dict):
        raise PlanCompileError(
            active_cfg.diag("invalid_plan_schema"),
            "plan must be a JSON object",
        )
    if plan.get("schema_id") != expected_schema:
        raise PlanCompileError(
            active_cfg.diag("invalid_plan_schema"),
            f"expected schema_id '{expected_schema}', got {plan.get('schema_id')!r}",
        )

    if bool(plan.get("auto_publish")):
        raise PlanCompileError(
            active_cfg.diag("auto_publish_forbidden"),
            "plan.auto_publish must be false",
        )
    if plan.get("approval_required_before_post") is not True:
        raise PlanCompileError(
            active_cfg.diag("approval_required"),
            "plan.approval_required_before_post must be strictly true",
        )

    rights, plan_rights_mode, plan_proof_ref, plan_attr, plan_risk, plan_reasons = (
        _validate_plan_rights(plan, active_cfg)
    )
    has_commentary = bool(rights.get("has_transformative_commentary", False))

    clips = plan.get("clips")
    if not isinstance(clips, list):
        raise PlanCompileError(
            active_cfg.diag("invalid_clips_container"),
            "plan.clips must be a list",
        )

    plan_source_uri = str(plan.get("source_uri") or "").strip()
    session_id = str(plan.get("session_id") or "session_unknown").strip()
    ass_map = ass_paths_by_clip_id or {}
    out_dir_path = Path(output_dir) if output_dir is not None else None

    draft_jobs: list[dict[str, Any]] = []
    for idx, clip in enumerate(clips):
        if not isinstance(clip, dict):
            raise PlanCompileError(
                active_cfg.diag("invalid_clip_entry"),
                f"clip[{idx}] must be a JSON object",
            )
        clip_draft = clip.get("scheduler_draft")
        if clip_draft is not None:
            if not isinstance(clip_draft, dict):
                raise PlanCompileError(
                    active_cfg.diag("invalid_clip_entry"),
                    f"clip[{idx}].scheduler_draft must be a JSON object",
                )
            if bool(clip_draft.get("auto_publish")):
                raise PlanCompileError(
                    active_cfg.diag("auto_publish_forbidden"),
                    f"clip[{idx}].scheduler_draft.auto_publish must be false",
                )
            if (
                "approval_required_before_post" in clip_draft
                and clip_draft["approval_required_before_post"] is not True
            ):
                raise PlanCompileError(
                    active_cfg.diag("approval_required"),
                    f"clip[{idx}].scheduler_draft.approval_required_before_post must be strictly true",
                )

        clip_rights_mode = str(clip.get("rights_mode") or plan_rights_mode).strip().lower()
        if clip_rights_mode not in allowed_modes:
            raise PlanCompileError(
                active_cfg.diag("rights_mode_disallowed"),
                f"clip[{idx}] rights_mode '{clip_rights_mode}' is not permitted",
            )
        clip_proof_ref = str(clip.get("rights_proof_ref") or plan_proof_ref).strip()
        if clip_rights_mode in proof_required_modes and len(clip_proof_ref) < min_proof_chars:
            raise PlanCompileError(
                active_cfg.diag("missing_proof_ref"),
                f"clip[{idx}] rights_mode '{clip_rights_mode}' requires proof_ref",
            )

        start_f, end_f = _validate_numeric_window(clip, idx, active_cfg)
        clip_id = str(clip.get("clip_id") or f"clip_{idx}").strip()
        source_uri = str(clip.get("source_uri") or plan_source_uri).strip()
        layout_obj = clip.get("layout") if isinstance(clip.get("layout"), dict) else {}
        layout_mode = str(layout_obj.get("layout_mode") or "dual_region_vertical")

        ass_target = ass_map.get(clip_id, clip.get("ass_path"))
        ass_path = str(ass_target) if ass_target is not None else None
        filter_result = build_vertical_clip_filtergraph(
            start_sec=start_f,
            end_sec=end_f,
            layout_mode=layout_mode,
            ass_path=ass_path,
            include_audio=include_audio,
            resolve_ass_path=resolve_ass_paths,
            cfg=active_cfg,
        )

        raw_caption = clip.get("caption_text")
        if raw_caption is None:
            hooks = clip.get("matched_hooks")
            raw_caption = " ".join(str(h) for h in hooks) if isinstance(hooks, list) else ""
        caption_hint = normalize_caption_text(str(raw_caption), cfg=active_cfg)

        out_name = f"{_safe_clip_stem(clip_id)}{container_ext}"
        output_path = str(out_dir_path / out_name) if out_dir_path is not None else out_name
        ffmpeg_argv = _build_ffmpeg_argv(
            source_uri=source_uri,
            filter_result=filter_result,
            output_path=output_path,
            include_audio=include_audio,
            cfg=active_cfg,
        )

        effective_risk = _resolve_clip_risk(
            plan_risk,
            clip_rights_mode,
            clip_draft if isinstance(clip_draft, dict) else None,
            has_commentary,
            active_cfg,
        )
        attribution_required = bool(clip.get("attribution_required", plan_attr))
        source_prefix = str(clip.get("plan_sha256_prefix") or plan.get("plan_sha256_prefix") or "")

        scheduler_envelope = {
            "envelope_schema": envelope_schema,
            "draft_only": True,
            "approval_required_before_post": True,
            "auto_publish": False,
            "ad_monetization_risk": effective_risk,
            "rights_mode": clip_rights_mode,
            "rights_proof_ref": clip_proof_ref,
            "attribution_required": attribution_required,
            "caption_text_hint": caption_hint,
            "source_clip_id": clip_id,
            "source_plan_sha256_prefix": source_prefix,
        }
        job_body: dict[str, Any] = {
            "clip_id": clip_id,
            "source_uri": source_uri,
            "output_path": output_path,
            "start_sec": round(start_f, precision),
            "end_sec": round(end_f, precision),
            "duration_sec": round(end_f - start_f, precision),
            "layout_mode": layout_mode,
            "canvas_px": filter_result["canvas_px"],
            "regions": filter_result["regions"],
            "rights_mode": clip_rights_mode,
            "rights_proof_ref": clip_proof_ref,
            "attribution_required": attribution_required,
            "ad_monetization_risk": effective_risk,
            "rights_reasons": list(plan_reasons),
            "caption_text_hint": caption_hint,
            "ass_path": ass_path,
            "ass_filter_expr": filter_result["ass_filter_expr"],
            "filter_complex": filter_result["filter_complex"],
            "ffmpeg_argv": ffmpeg_argv,
            "dry_run_only": True,
            "draft_scheduler_envelope": scheduler_envelope,
        }
        job_sha, job_prefix = _sha256_pair(job_body, prefix_chars)
        job_body["job_sha256"] = job_sha
        job_body["job_sha256_prefix"] = job_prefix
        draft_jobs.append(job_body)

    bundle_body: dict[str, Any] = {
        "schema_id": bundle_schema,
        "source_schema_id": expected_schema,
        "grid_schema_id": active_cfg.schema_id,
        "regime": active_cfg.regime,
        "session_id": session_id,
        "source_uri": plan_source_uri,
        "source_plan_sha256_prefix": str(plan.get("plan_sha256_prefix") or ""),
        "draft_only": True,
        "approval_required_before_post": True,
        "auto_publish": False,
        "ad_monetization_risk": plan_risk,
        "rights_mode": plan_rights_mode,
        "rights_proof_ref": plan_proof_ref,
        "attribution_required": plan_attr,
        "rights_reasons": list(plan_reasons),
        "draft_job_count": len(draft_jobs),
        "draft_jobs": draft_jobs,
    }
    bundle_sha, bundle_prefix = _sha256_pair(bundle_body, prefix_chars)
    bundle_body["bundle_sha256"] = bundle_sha
    bundle_body["bundle_sha256_prefix"] = bundle_prefix
    return bundle_body
