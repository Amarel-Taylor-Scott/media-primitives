---
name: media-primitives
description: Pure-stdlib FFmpeg two-pass filtergraph path escaping, atrim-before-aresample validation, vertical layout filtergraph builders, and fail-closed draft-only clip plan compilation.
---

# media-primitives

Compile draft-only vertical video jobs and validate FFmpeg filtergraphs deterministically using only the Python standard library.

## Guardrails
- Fail closed unless `auto_publish` is strictly `false`, `approval_required_before_post` is strictly `true`, `rights` allows clipping (`allowed` or `allowed_to_clip` strictly `true`), and non-original clips include a valid `proof_ref`.
- Propagate `ad_monetization_risk` (including `high_reused_content_review_risk`) onto every emitted job and `draft_scheduler_envelope`.
- Always emit FFmpeg `argv` lists (never `shell=True` command strings) and escape unquoted subtitle paths with the two-pass filtergraph matrix.
- Keep `atrim` and `asetpts=PTS-STARTPTS` before `aresample` on every audio trim chain.

## Workflow
1. Inspect active grid defaults: `media-primitives grid-status --regime default`.
2. Escape subtitle paths for unquoted filtergraph options: `media-primitives escape-path "it's,test[1];a:b.ass" --ass-filter`.
3. Validate filtergraph ordering: `media-primitives validate-graph "<filtergraph>" --require-atrim`.
4. Compile a `universal.stream_clip_plan.v1` plan into a draft-only bundle: `media-primitives compile-plan <plan.json> --out <bundle.json>`.
5. Verify local FFmpeg path-escaping compatibility: `media-primitives smoke-test`.
