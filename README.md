# media-primitives

Pure-stdlib MIT utilities for deterministic FFmpeg filtergraph path escaping, `atrim`-before-`aresample` filtergraph ordering validation, vertical layout filtergraph construction (`full_vertical_crop` and `dual_region_vertical`), and fail-closed draft-only compilation from `universal.stream_clip_plan.v1` to `universal.draft_publish_bundle.v1`.

## Install

```bash
pip install -e .
```

Zero runtime dependencies outside the Python 3.10+ standard library. Tunable dimensions, frame rates, codecs, bitrates, escaping matrices, diagnostic codes, and Unicode normalization rules live in `config/media_primitives_grid.json` (bundled into wheels under `media_primitives/config/media_primitives_grid.json`).

## Subcommands

- `media-primitives escape-path <path> [--no-resolve] [--ass-filter] [--quote-option]`
  - Applies the live-verified two-pass unquoted FFmpeg filtergraph escaping sequence (`level1` `\`/`'`/`:` followed by `level2` `\`/`'`/`:`/`,`/`;`/`[`/`]`), emits `ass=filename=<escaped>`, or wraps an option value in single quotes.
- `media-primitives validate-graph <graph> [--file] [--require-atrim]`
  - Checks quote- and escape-aware bracket balance, `atrim`-before-`aresample` ordering, and `asetpts=PTS-STARTPTS` presence after `atrim`.
- `media-primitives compile-plan <plan.json> [--out bundle.json] [--output-dir dir] [--ass-map map.json] [--no-audio] [--resolve-ass-paths]`
  - Fails closed if `schema_id` mismatches, `auto_publish` is truthy, `approval_required_before_post` is not strictly `true`, `rights` is missing or denied (`allowed` / `allowed_to_clip` must be strictly `true` whenever present, and at least one must be present), non-original clips lack a `proof_ref`, or clip timestamps are non-finite / negative / inverted.
  - Propagates `ad_monetization_risk` (including `high_reused_content_review_risk`) onto every job and `draft_scheduler_envelope`.
  - Emits per-clip FFmpeg dry-run `argv` lists (never `shell=True`), NFKC-normalized Unicode caption text hints (preserving non-Latin scripts such as `Straße`, `مرحبا!`, and `日本語、`), and SHA-256 digests.
- `media-primitives smoke-test [--ffmpeg-bin ffmpeg] [--require-ffmpeg]`
  - Generates a tiny synthetic `color` + `anullsrc` render in `/tmp` burning an ASS file named `it's,test[1];a:b.ass` and removes the temp directory on exit.
- `media-primitives grid-status [--regime default|high_quality]`
  - Prints the resolved immutable configuration grid snapshot.

## Rights Schema Compatibility

`compile_clip_plan` accepts `rights.allowed_to_clip: true` (emitted by `stream-highlight-planner`) as well as `rights.allowed: true`. If either key is present with any value other than strictly `true`, or if neither key is present, compilation fails closed with `ERR_RIGHTS_MISSING_OR_DENIED`.

## Testing

```bash
pytest -q
```
