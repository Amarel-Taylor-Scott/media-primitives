# Attribution, Prior Art, and Originality Notice

This repository contains **original, clean-room Python standard library implementations** released under the MIT License (`LICENSE`). Zero third-party binaries or copyrighted media are bundled.

| Concept Used | Foundational Reference / Standard | Our Implementation |
| :--- | :--- | :--- |
| FFmpeg Filtergraph Escaping & Ordering | FFmpeg filtergraph documentation (user-installed binary; not bundled) | Two-pass path escaping and `atrim`-before-`aresample` order validator. |
| Vertical Framing Layouts | Standard `9:16` editorial composition patterns | Declarative `full_vertical_crop` and `dual_region_vertical` filtergraph builders. |
| Draft-Only Safety Contract | Editorial approval best practices | Fail-closed compilation from `universal.stream_clip_plan.v1` to `universal.draft_publish_bundle.v1`. |

Please report any missing attribution or license notice issue via the repository tracker.
