# bd_shrink — Budget Accuracy & Rewrite Plan

Branch: `plan/budget-and-rewrite` (planning only, no functional changes yet)

## Goals

1. Make BD50 → BD25 (or arbitrary target) sizing accurate and predictable.
2. Reduce failure modes from the bash ↔ embedded-Python boundary.
3. Keep the CLI/TUI behavior and resumability users rely on.
4. Decide between targeted refactor vs. Rust rewrite based on evidence, not
   guesswork.

## Current state (baseline)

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

## Budget problems found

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
- **Audio is passthrough only** (TrueHD/PCM can consume many GB). BD-RB
  re-encodes audio to configured bitrates by default.

## Reference notes from BD Rebuilder 0.62.16 docs

Extracted to `/tmp/opencode/bdreb_docs/` (README.TXT, HIDDENOPTS.TXT,
CHANGES.TXT) from the freeware distribution; design reference only.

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

## Options

### Option A — Targeted evolution (recommended first)

Keep the bash entrypoint and resumable workflow, move the Python out of
heredocs into a `bd_shrink/` package, and fix sizing.

1. **Extract Python into modules** with a small `python3 -m bd_shrink ...`
   entrypoint (or keep per-phase CLI calls):
   - `bd_shrink/mpls.py`, `probe.py`, `classify.py`, `budget.py`, `encode.py`,
     `rebuild.py`
   - No behavior change at first; purely mechanical extraction.
2. **Add test suite** (`pytest` + `unittest`):
   - MPLS fixtures: IGS, BD-J, seamless branching, SubPath clips.
   - Classify fixtures: menus/extras/orphans/alternate cuts.
   - Budget fixtures: SD extras, multiple audio tracks, huge PGS, multi-clip,
     movie-only, `--no-extras`, negative remaining space, 1 Mbps floor.
3. **Redesign budget in two stages**:
   - *Pre-budget (dry-run)*: estimates for menus/extras/audio/subs with an
     explicit estimate table and confidence/warnings.
   - *Final budget (before main encode)*: measure real bytes already on disk:
     encoded extras video/audio/subs, extracted main audio, extracted PGS
     subs, copied menu/orphan clips, measured per-clip remux overhead; then
     `main_video_bitrate = f(target − measured_other_bytes)`.
4. **Extras sizing** — pick one:
   - Encode extras first, measure actual bytes, then allocate main (simplest,
     uses existing phase order).
   - Or sample-based CRF prediction (`SAMPLE_SIZE`/`SAMPLE_GROUP`) for
     dry-run estimates; correct with a second pass if >2% over.
   - Make `--extras-crf`, `--extras-scale`, `--extras-audio` actually affect
     the estimate/preview.
5. **Main audio/subtitles**: sum per-clip extracted file sizes (not
   first-clip × duration). Account for clip trims (`in_time`/`out_time`) in
   duration if they differ from full clip length.
6. **Margins/overhead**: replace fixed 200 MB with measured/estimated mux
   overhead; make safety margin configurable; warn on infeasible target and
   on bitrate floor; report estimated vs actual final size delta.
7. **Keep-original-if-fits** check + optional `--fixed-bitrate` / `--fixed-crf`
   test hooks.
8. **Optional audio re-encode mode** (biggest size lever; matches BD-RB
   behavior): off by default to preserve current passthrough semantics.

### Option B — Rust rewrite

Only if a single typed binary, no bash+python runtime, stronger testing, and
easier long-term maintenance outweigh rewrite cost.

- Workspace: `bd-shrink-core` (library: mpls, probe, classify, budget, state)
  + `bd-shrink` (clap CLI, optional ratatui/indicatif TUI).
- External commands remain external (ffmpeg, tsMuxeR, ISO/burn tools).
  Keep `systemd-run` wrapper or replace with resumable state machine.
- Incremental migration path (do not big-bang):
  1. Rust crate for MPLS parser + JSON CLI; parity tests against Python
     fixtures on real `.mpls` files.
  2. Rust budget engine + golden tests; called from bash as `bd-budget`
     while the rest stays as-is.
  3. Port classify → inventory → encode orchestration → rebuild → TUI.
  4. Retire Python heredocs and eventually the bash wrapper.
- Risks: duplicate logic during transition, resumability/state parity,
  `.work` compatibility, TUI rewrite, more code for same external-tool glue.

## Recommended sequence

1. **Branch A1**: extract Python into `bd_shrink/` package + add pytest with
   existing-behavior tests (MPLS parser, classify, budget).
2. **Branch A2**: two-stage budget redesign + measured sizing + flags wiring +
   warnings; validate with dry-run on real discs and a synthetic short encode.
3. **Branch A3**: optional extras CRF prediction / size-correcting second pass,
   keep-original-if-fits, optional audio re-encode.
4. **Decision point**: after A1–A3, evaluate whether a Rust port of the core
   (`mpls` + `budget`) is still worth it. If yes, start with the standalone
   Rust budget/MPLS crate (Option B step 1–2), keeping the working pipeline
   intact.

## Test/verification plan

- Unit: parser/classify/budget fixtures (above).
- Integration: `-n` dry-run on sample BDMV sources; small synthetic clip
  through ffmpeg/tsMuxeR; verify resume (re-run without `-f`).
- Acceptance: output size within ±1–2% of target on BD50→BD25 movie-only and
  surgical cases; no regression on ISO/burn flags.
- Keep old vs new budget output side-by-side during rollout.

## Open questions

1. Prefer Option A (Python-first accuracy) or jump to Rust core early?
2. Is audio passthrough a hard requirement, or is optional audio re-encode
   (BD-RB-style, 640k AC3 / 128k commentary) acceptable as opt-in?
3. Exact target semantics: `--target 23` today means 23 GiB; BD-RB BD25 is
   23,500 MB. Keep current default or align/allow explicit units?
4. Should out-of-spec output trigger an automatic size-correcting re-encode
   (time cost) or only a warning?
5. How much do we preserve `.work` layout / resume compatibility across
   versions?
