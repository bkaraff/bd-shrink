# bd_shrink — Budget Accuracy Plan

Status: implemented on `refactor/python-package` (PR #6). This document records the original decisions and plan; see [Progress](#progress) for implementation status.

## Decisions

1. **Language: stay bash + Python.** A Rust rewrite is not a goal. Keep the
   existing setup; only consider Rust later if a specific need appears.
2. **Audio:** keep passthrough, add opt-in audio re-encoding. Make the existing
   `--main-audio` (640k), `--commentary-ab` (128k), and `--extras-ab` (128k)
   flags functional via a new opt-in mode (`--reencode-audio` or
   `--audio-mode copy|reencode`). Lossless tracks (TrueHD, DTS-HD MA, PCM)
   re-encode to AC3 in that mode; lossy tracks (DTS core, AC3) can remain
   passthrough unless forced. Default stays passthrough for now; evaluate
   flipping the default after measuring real size/quality trade-offs.
   Budget must use exact target bitrates in re-encode mode and source
   bitrates/measured sizes in passthrough mode.
3. **Target semantics:** define units explicitly and move the budget math to
   bytes/MiB internally. Align the default effective target with BD-RB
   (`23500 MiB` for BD25) while keeping `--target` ergonomic and documented.
   Replace the fixed `OVERHEAD_MB=200` subtraction with measured/estimated
   per-component overhead.
4. **Size-correcting second pass:** deferred. Implement validation, a clear
   estimated-vs-actual delta report, and warnings now; leave a hook for an
   automatic follow-up pass later.
5. **`.work` resume compatibility:** not required across versions. Resume
   within the same version must keep working, but the state layout may
   change.

## Goals

1. Make BD50 → BD25 (or arbitrary target) sizing accurate and predictable.
2. Reduce failure modes from the bash ↔ embedded-Python boundary.
3. Keep CLI/TUI behavior and resumability users rely on.
4. Keep the implementation in bash + Python.

## Current state (baseline before this plan)

- Single `bd_shrink.sh` (2,641 lines): ~1,490 lines bash + ~1,150 lines Python
  across 12 heredocs.
- Pipeline phases:
  1. Inventory (`parse_mpls` at 874–985) — MPLS binary parsing + ffprobe
  2. Classify (1197–1383) — main movie / extras / menus / orphans
  3. Budget (1386–1588) — bitrate calculation (the core logic)
  4. Encode (1589–2196) — extras CRF, main two-pass/single-pass VBR
  5. Rebuild (2197–2563) — surgical in-place replacement or fresh tsMuxeR
  6. Validate (2564–2641) — structural checks + size warning only
- No automated tests in the repo.
- External dependencies do all heavy lifting: ffmpeg/ffprobe, tsMuxeR,
  systemd-run, genisoimage/xorriso/growisofs, gum.

## Budget problems found (baseline before this plan)

- **Extras estimate is a flat 3 Mbps** for every HD clip. `--extras-crf` is not
  passed to budget; `--extras-scale` and `--extras-audio-bitrate` are passed
  but unused. Changing them does not change the budget.
- **Exact sizes are available but unused.** Phase 4 extracts audio/subtitles
  and encodes extras *before* the main movie, yet main bitrate is fixed in
  Phase 3 from guesses. Remaining space should come from measured bytes.
- **Main audio estimate** uses only the first main clip's audio streams ×
  total duration, with hardcoded fallback bitrates; wrong for multi-clip /
  seamless-branching titles and lossless tracks.
- **Subtitles are not budgeted** (PGS `.sup` can be tens/hundreds of MB).
- **Fixed 5% video margin + flat 200 MB overhead** with no measured per-track
  mux overhead; combined with extras guess, output can undershoot or overshoot.
- **No final size correction** and no warning when the 1 Mbps floor makes the
  target unreachable.
- **No "keep original if it fits"** check (BD-RB skips re-encoding when source
  already fits target).
- **Audio passthrough only** (TrueHD/PCM can consume many GB), and the audio
  bitrate flags are dead code.

## Reference notes from BD Rebuilder 0.62.16 docs

From the BD Rebuilder 0.62.16 freeware archive (`BD-RBV06216.zip`, linked from
https://forum.doom9.org/showthread.php?t=143716; mirror
https://jammernhilftnichts.de/jdobbs/BD-RBV06216.zip): `README.TXT`,
`HIDDENOPTS.TXT`, and `CHANGES.TXT`. Design reference only.

- Target size defaults: `BD25_SIZE=23500` (MB), `BD50_SIZE=47366`,
  `BD9_SIZE=8032`, `BD5_SIZE=4469`.
- CRF sizing by sampling: `NEW_CRF_PREDICTION=1` (default),
  `SAMPLE_GROUP` (frames per sample group), `SAMPLE_SIZE` (frames per sample).
- Size-correcting second pass when one-pass CRF oversizes by ≥2%
  (CHANGES.TXT v0.50.06).
- `QUICK_CRF` by target: BD5=30, BD9=24, BD25=20.
- Explicit mux-overhead adjustments per audio track (mono/stereo AC3,
  "audio bitrates poorly sized due to muxing overhead", fixed Dolby Vision
  track size).
- Quality/override controls: `FIXED_BITRATE`, `FIXED_CRF`, `FORCE_ENCODE`,
  `FORCE_NOENCODE`, `QUICK_USE_QUALITY`, `AUTO_TWOPASSONLY`.
- Not relevant: `alternate.txt` (MKV/MP4 presets), bundled Windows binaries.

## Plan

### A1 — Extract Python into a package + tests

- Move the 12 heredocs into `bd_shrink/` modules (`mpls.py`, `probe.py`,
  `classify.py`, `budget.py`, `precompute.py`, `encode.py`; rebuild and CLI
  orchestration stay in bash) with mechanical behavior preservation.
- Add a `unittest` suite (implemented with the stdlib, not pytest):
  - MPLS fixtures: IGS, BD-J, seamless branching, SubPath clips.
  - Classify fixtures: menus/extras/orphans/alternate cuts.
  - Budget fixtures: SD extras, multiple audio tracks, huge PGS, multi-clip,
    movie-only, `--no-extras`, negative remaining space, 1 Mbps floor.
- Keep the bash wrapper/CLI/TUI interface unchanged.

### A2 — Budget redesign (two-stage, measured)

- **Pre-budget (dry-run):** estimate menus, extras, audio, subtitles with an
  explicit estimate table and warnings. Wire `--extras-crf` /
  `--extras-scale` / `--extras-audio` into estimates.
- **Final budget (before main encode):** use real bytes already on disk:
  encoded extras video/audio/subs, extracted main audio, extracted PGS
  subs, copied menu/orphan clips, measured per-clip remux overhead; then
  `main_video_bitrate = f(target − measured_other_bytes)`.
- **Extras sizing:** encode extras first, measure actual bytes, allocate the
  remainder to main. (Optional later: sample-based CRF prediction for
  dry-run previews.)
- **Main audio/subtitles:** sum per-clip extracted sizes; account for
  `in_time`/`out_time` trims where they differ from full clip length.
- **Overhead/margins:** measured/estimated per-track mux overhead; configurable
  safety margin; warn on infeasible target and bitrate floor; report
  estimated vs actual final size delta.
- **Target units:** bytes/MiB internally; default aligns with BD-RB
  `23500 MiB`; document `--target` units clearly.
- Add "keep original if it fits" check and test hooks
  (`--fixed-bitrate` / `--fixed-crf`).

### A3 — Audio re-encode (opt-in) and polish

- Add `--reencode-audio` / `--audio-mode` using `--main-audio`,
  `--commentary-ab`, `--extras-ab`.
- Budget uses exact target bitrates in re-encode mode; passthrough uses
  measured sizes.
- Validate output size report and warnings; leave hook for size-correcting
  second pass (deferred).
- Evaluate whether re-encoding should become the default.

## Test/verification plan

- Unit: parser/classify/budget fixtures (above).
- Integration: `-n` dry-run on sample BDMV sources; small synthetic clip
  through ffmpeg/tsMuxeR; verify resume (re-run without `-f`).
- Acceptance: output size within ±1–2% of target on BD50→BD25 movie-only and
  surgical cases; no regression on ISO/burn flags.
- Keep old vs new budget output side-by-side during rollout.

## Progress

- **A1 complete** on `refactor/python-package`: Python moved to `bd_shrink/`
  modules, unittest suite in `tests/` (including an ffmpeg MKV dry-run smoke
  test), and a pre-existing unbound-defaults bug found by the smoke test fixed
  (`COMMENTARY_AUDIO_BITRATE`, `BURN_SPEED`, `OVERRIDE_*`).
- **A2 complete** on `refactor/python-package`:
  - Target math in MiB, default 23500 MiB (BD-RB BD25), `--target` GiB decimals
  - Defaults: 2% safety margin, 3% M2TS mux overhead, 32 MiB fixed overhead
  - `--extras-crf` / `--extras-scale` wired into extras estimates; pre-budget
    summary shows target/margin/overhead/menus/extras/audio/subs/bitrate and
    warnings
  - Two-stage final budget: `encode.py` encodes extras, extracts main
    audio/subs, measures actual files, calls `finalize_budget`, writes final
    `budget.json`/`.budget_values.txt`, then encodes main
  - Keep-original-if-fits for main video in surgical mode; movie-only disabled
  - `--fixed-bitrate` / `--fixed-crf` overrides; Phase 6 reports actual vs
    target/estimated size
  - Trim note: encoder encodes full clip files, so movie-only duration uses
    the first playlist's clip durations (not playlists' trimmed duration)
  - `--extras-ab` remains passthrough until A3 audio re-encode
- **A3 complete** on `refactor/python-package`:
  - `--reencode-audio` opt-in mode; default remains passthrough
  - Re-encodes lossless/non-BD audio and tracks above target to AC3 at
    `--main-audio` (640k primary), `--commentary-ab` (128k secondary),
    `--extras-ab` (128k extras); compatible lossy at/below target stays copy;
    MPEG audio skipped
  - Shared policy `budget.effective_audio_bitrate_bps` used by pre-budget
    estimates and `encode.py` extraction; measured stage captures actual AC3
    sizes
  - Summary reports audio mode; docs/tests updated
- **Output and ISO fixes** on `refactor/python-package`:
  - `-o` pointing at an existing parent directory creates a source-named
    subdirectory without requiring `-f` unless that child already exists
  - `--iso` prefers tsMuxeR 4+ `--bdmv-to-iso` for UDF 2.50 output, falls back
    to `genisoimage`/`mkisofs`, verifies UDF with `file`, and atomically moves
    the validated image into place
  - ISO creation failures abort while retaining the BDMV folder
- **Next:** review and merge PR #6; continue real-disc validation of surgical
  and BD-J cases before burning.
