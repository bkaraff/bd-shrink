# AGENTS.md — bd_shrink.sh

## Project overview

**Bash** driver script that shrinks BD50 Blu-ray backups or video files to BD25-compatible BDMV folders or verified UDF Blu-ray ISOs. A Python package in `bd_shrink/` handles MPLS binary parsing, probing/inventory, classification, budget, precompute, and encoding. Output is authored with `tsMuxeR`.

- Source: BDMV folder, parent folder containing `BDMV/`, ISO image file (`.iso`), or a single video file (`.mkv`/`.mp4`/`.m4v`)
- `--movie-only` is the reliable mode; default surgical mode preserves original menus and structure (IGS/HDMV and BD-J, though BD-J discs warn and should be tested)
- `--codec hevc` uses `libx265` and `V_MPEGH/ISO/HEVC` (requires a `tsMuxeR` build with HEVC support)

## Key commands

```bash
# Syntax check
bash -n bd_shrink.sh

# Python tests (stdlib unittest, no pytest needed)
python3 -m unittest discover -s tests -v

# Interactive TUI (auto-launched when -s/-o omitted)
./bd_shrink.sh

# Movie-only — fresh BD, no menus, works on any disc including BD-J
./bd_shrink.sh -s /path/to/BDMV -o /output -f --movie-only

# Surgical — keep menus; preserves IGS and BD-J structure
./bd_shrink.sh -s /path/to/BDMV -o /output -f

# Single video file (forces movie-only)
./bd_shrink.sh -s movie.mkv -o /output -f

# ISO image input (auto-mounts or extracts)
./bd_shrink.sh -s disc.iso -o /output -f --movie-only

# Burn directly to BD-R (pipes genisoimage into growisofs; no temp ISO)
./bd_shrink.sh -s /path/to/BDMV -o /output -f --movie-only --burn

# Create a verified UDF Blu-ray ISO
./bd_shrink.sh -s /path/to/BDMV -o /output -f --movie-only --iso

# Create ISO for archival + burn
./bd_shrink.sh -s /path/to/BDMV -o /output -f --movie-only --burn --iso

# Dependency check (no source/output needed)
./bd_shrink.sh --install-deps
```

## Architecture

Python logic lives in `bd_shrink/` (`mpls.py`, `probe.py`, `classify.py`, `budget.py`, `precompute.py`, `encode.py`), invoked as standalone scripts by `bd_shrink.sh` (which resolves `SCRIPT_DIR`/`PY_PKG_DIR` via `readlink -f` on `BASH_SOURCE[0]`). The `bd_shrink/` directory must stay next to `bd_shrink.sh` (symlink invocations work; standalone copies fail early in `check_deps`). Modules use only the Python stdlib and are covered by `tests/` (unittest). The bash driver is `bd_shrink.sh`, shebang `#!/usr/bin/env bash`, `set -euo pipefail` + `trap ... ERR`; the bash `ERR` trap and `set -e` apply only to the surrounding shell, not inside Python.

Phases:

1. **Inventory** — parse `.mpls`, probe `.m2ts` via ffprobe → `inventory.json`
2. **Classify** — largest HD playlist(s) = main movie; rest = extras/menus → `classify.json`
3. **Budget (pre)** — dry-run estimate: target in MiB (default 23500), safety margin, fixed + mux overhead, menus/orphans, extras (scaled by CRF/scale), main audio/subtitle estimates → `budget.json`
4. **Encode** — encode extras + extract main audio/subtitles; measure actual files and re-finalize `budget.json`/`.budget_values.txt` (`budget.finalize_budget`), then encode main video (single/two-pass VBR, or CRF with `--fixed-crf`). If original main clips fit the measured remaining budget (surgical mode), skip main re-encode and copy originals. Then rebuild.
5. **Rebuild** — surgical (replace M2TS in place, keep menus) or fresh `tsMuxeR` authoring (`--movie-only`)
6. **Validate** — file/CLPI checks

**Two `run_ff` functions, do not confuse them**: the bash `run_ff()` (top of file) wraps commands in `systemd-run --user --wait` (transient service survives a shell crash). A *separate* Python `run_ff()` inside `bd_shrink/encode.py` wraps `subprocess.run` and implements per-clip resume by skipping outputs that already exist.

**Phase 4 runs as a single `python3 -u bd_shrink/encode.py` process** (one invocation, all extras + main clips). Phase 4/5 metadata is precomputed by one `systemd-run` call running `bd_shrink/precompute.py`, writing `.work/.*.txt` dotfiles that bash then reads with `read`/`while read` loops. Adding data for later phases means adding a dotfile in `precompute.py` and a matching `read` loop.

**Resumability**: the encode phase skips clips whose output already exists. After a crash or interruption, re-run the same command (without `-f`) to resume from where it left off. Do NOT delete the `.work` directory or use `-f` when resuming.

## Modes

| Mode | Result | Caveats |
|------|--------|---------|
| `--movie-only` | Fresh BD with one main-movie playlist | Always works; no menus |
| Default (surgical) | Original menus/structure preserved | Works for IGS and BD-J; re-encoded clips get new CLPI metadata |

## Flag interactions

- `--movie-only` implies `--keep-one`
- `--no-extras` skips extras encoding but keeps menus (surgical only)
- `--target` is in GiB (decimals allowed); default is 23500 MiB (BD-RB BD25), not 23 GiB
- Budget math (`bd_shrink/budget.py`): 2% default safety margin, 3% M2TS mux overhead, 32 MiB fixed overhead; override with `--safety-margin`, `--overhead-mb`
- `encode.py` rewrites `budget.json` and `.budget_values.txt` after stage 1; `precompute.py` only writes pre-budget values
- `--fixed-bitrate` / `--fixed-crf` override main video sizing (fixed CRF bypasses target enforcement)
- Keep-original-if-fits applies to the main video in surgical mode (original main clips fit remaining budget after measured extras/menus → copy instead of encode; skipped for movie-only and fixed overrides)
- Audio is passthrough (stream copy) by default. `--reencode-audio` enables opt-in AC3 re-encode using `--main-audio` (640k primary), `--commentary-ab` (128k secondary), `--extras-ab` (128k extras); lossless/non-BD codecs and tracks above target are re-encoded, compatible lossy tracks at/below target are copied, MPEG audio skipped. Policy lives in `budget.effective_audio_bitrate_bps` and is shared by pre-budget and `encode.py`.
- `-f` is checked **before** dry-run exit — needed even with `-n` if output exists
- `--iso` creates a UDF 2.50 Blu-ray ISO (prefers tsMuxeR 4+ `--bdmv-to-iso`, then `genisoimage`/`mkisofs`, which produce UDF 2.00); requires `file` to verify UDF and aborts on failure while retaining the BDMV folder. `--burn --iso` also creates one and then burns from it
- `--codec h264` (default) uses `libx264`; `--codec hevc` uses `libx265`
- `--nice` with no argument defaults to `N=19`; valid range 0–19. Applied via `systemd-run --property=Nice` for the bash `run_ff` and `nice -n` for encoder subprocesses inside the Phase 4 Python process.
- `MAIN_PASSES` controls single- vs two-pass encoding. Set to `1` via `--main-passes 1` for faster encode (matches BD-Rebuilder's "Very Fast" mode). Default is `2` (quality).
- `--clean-work` removes the work directory after a successful run; by default it is retained for inspection/resume. `--work DIR` overrides the default `<output>.work` location.
- `--tui` forces the interactive TUI (requires `gum`); it otherwise auto-launches when `-s`/`-o` are omitted on an interactive terminal.

## Burn path

`--burn` alone pipes `genisoimage -udf -allow-limited-size` directly to `growisofs` — no temp ISO (both required). `--burn --iso` creates an ISO first, then burns it with `growisofs`, falling back to `xorriso -as cdrecord` if `growisofs` is absent.

Critical details:

- `genisoimage` and `growisofs` are required for direct burning
- `burn_output()` resolves full binary paths via `command -v` before passing to `run_ff()`, because `run_ff()` launches via `systemd-run` with a restricted `PATH` (`/usr/local/bin:/usr/bin:/bin`) that may not include Homebrew or other non-standard bin directories
- `MKISOFS` is set to the full path of `genisoimage` when calling `growisofs` because `/usr/bin/mkisofs` on this system is `xorriso`'s stub and does **not** support `-udf`
- `--iso` writes to a temporary sibling first and moves it to the final path only after `file` confirms UDF; failure aborts and removes only the temporary image
- `-allow-limited-size` is required; M2TS files commonly exceed 4 GiB
- UDF 2.00 is what `genisoimage` produces; players that strictly require UDF 2.50 may still reject the disc. tsMuxeR `--bdmv-to-iso` produces UDF 2.50.
- No MD5 verification; growisofs handles BD-R write verification internally

## Menu preservation (surgical mode)

Menu clips are excluded from re-encoding via three signals:

1. `PlayList_type == 1` read from the MPLS `AppInfoPlayList` struct
2. Any playlist sharing a clip with a known menu playlist
3. Zero chapter marks + duration < 120 s (warnings, logos, transitions)

Their clips are copied verbatim so IGS (Interactive Graphics) overlays stay intact. Anything else classified as an extra is re-encoded to 720p.

### SubPath clips

The MPLS parser extracts SubPlayItem clips from SubPath entries (not just the main PlayList). SubPath length is a 4-byte uint per the BDMV spec. SubPath clips are added to the playitems list with duration 0 so they flow through inventory → classification → rebuild without affecting the playlist's total duration. This catches clips referenced only via sub-paths (e.g. menu background video, PiP, seamless branching).

### Orphan-clip safety net

After copying all playlist-referenced clips, the surgical rebuild does a final pass over `SOURCE/STREAM/*.m2ts` and copies any file not already in the output. This catches clips that exist on the disc but are referenced by navigation structures outside of MPLS (e.g. `MovieObject.bdmv` FirstPlayback/TopMenu entries).

## Dependencies

| Tool | Purpose | Note |
|------|---------|------|
| `ffmpeg` + `ffprobe` | Encoding/probing | rpmfusion-free on Fedora |
| `tsMuxeR` | BD authoring | Portable Linux CLI from the official [GitHub Releases](https://github.com/teaching-droid/tsMuxer/releases); user-local install supported |
| `bc` | Math | |
| `python3` | `bd_shrink/` package (stdlib only), tests | |
| `systemd-run` | Transient services for all `run_ff` subprocesses (encode precompute, rebuild, ISO, burn) | Required |
| `file` | Verify `--iso` image has a UDF filesystem | Required for `--iso` |
| `genisoimage` | Fallback UDF ISO writer; UDF creation for burn | |
| `growisofs` | BD-R burning | From `dvd+rw-tools` |
| `mount` | ISO mounting (optional) | For `.iso` input; falls back to `bsdtar` or `7z` if unavailable |
| `bsdtar` or `7z` | ISO extraction fallback | If `mount` unavailable |
| `gum` | Optional TUI | |

Run `./bd_shrink.sh --install-deps` to see install commands.

## Work directories

Default: `${OUTPUT}.work` (sibling of output). Configurable via `-w / --work`. When `-o` points to an existing parent directory without `BDMV/`, a source-named subdirectory is created; the `.work` directory stays a sibling of that subdirectory. The work directory is retained on success unless `--clean-work` is passed.

## Logging

Mirrored to a log file in `/var/log/bd-shrink` if writable, otherwise `~/.local/share/bd-shrink/logs`, named `bd_shrink_YYYYMMDD_HHMMSS.log`. Also mirrored to `${WORK_DIR}/bd_shrink.log` for convenience during resume.

## TUI mode

Auto-launched when `-s`/`-o` are omitted (requires `gum`). The TUI runs in a loop so any step can be revisited from the summary:

1. **Source** — fuzzy-filter contents of saved `SOURCE_ROOT`, or browse filesystem. Auto-detects BDMV (`index.bdmv`, `BDMV/index.bdmv`, `*/BDMV/index.bdmv`), video files (`.mkv`/`.mp4`/`.m4v`/`.m2ts`/`.ts`), or ISO files.
2. **Output** — text input with sensible default based on source name.
3. **Mode** — radio choice: *Full disc (keep menus, extras)* or *Movie-only (no menus, fresh BD)*.
4. **Output format** — radio choice: *Folder (BDMV)* or *ISO (.iso file)*.
5. **Encoding speed** — radio choice combining x264 preset + pass count: *Quality (slow, 2-pass)* (default), *Fast (medium, 1-pass)*, *Quick (fast, 1-pass)*, *Max Quality (slower, 2-pass)*, or *Extreme (veryslow, 2-pass)*.
6. **Overwrite** — checkbox shown only if output dir already exists.
7. **Summary** — colorized box with all choices, then action chooser: Start / Edit source / Edit output / Edit options / Cancel.

`SOURCE_ROOT` is persisted to `~/.config/bd-shrink/source_root`. Canceling any radio selection preserves the previous value. Pre-selection matches current state.

## Gotchas

- **bash only**: use `bash -n bd_shrink.sh` for syntax checks, not `zsh -n`.
- **`local` is only valid inside functions** in bash.
- Use `read < file` for line-oriented metadata reads; the script reads metadata files with `read`/`while read` loops, not `$(< file)`.
- `EXTRAS_CLIPS` and `MAIN_CLIPS` have trailing newlines from `while read` — trimmed with parameter expansion (`${VAR%$'\n'}`) before use.
- Playlist `clips` arrays are deduplicated during inventory assembly (preserving order), and budget clip sets are deduplicated across playlists.
- **Encode retries**: encoding retries failed ffmpeg commands up to 3 times and removes partial video from failed attempts; there is currently no post-encode NAL start-code validation of successful outputs.
- SRT subtitles are extracted but currently skipped when building tsMuxeR meta; PGS subtitles pass through. DVD/VobSub subtitles are filtered out.
- Movie-only mode omits menus and extras; sizing still accounts for estimated/measured audio, subtitles, and mux overhead, but final output size can vary from the estimate (reported in Phase 6).

## Known issues

- BD-J discs with Java code that depends on specific CLPI metadata (timestamps, PIDs) of re-encoded clips may malfunction. Most BD-J menus only play playlists, so surgical mode works for the majority of discs. If a BD-J disc fails, `--movie-only` is the fallback.
- Some discs have corrupt H.264 in source clips. The script skips these gracefully; the output will lack video for affected clips but won't fail.

## Recent improvements (v0.2.0+)

### Input enhancements
- **ISO image support** — accepts `.iso` input files; auto-mounts with `mount -o loop,ro` or falls back to `bsdtar`/`7z` extraction if unavailable
- **TUI validation** — updated source selection to accept `.iso` alongside `.mkv`/`.mp4`/`.m4v` files

### Current branch changes (refactor/python-package)
- **Python package extraction** — embedded Python logic moved into `bd_shrink/` with stdlib `unittest` coverage under `tests/`
- **Two-stage measured budget** — pre-budget estimates plus post-extraction measurement/finalization of extras, audio, subtitles, and main bitrate
- **Opt-in audio re-encode** — `--reencode-audio` with shared bitrate policy and AC3 re-encoding of lossless/oversized tracks
- **Output naming** — `-o <existing-parent>` creates a source-named subdirectory; explicit output paths remain unchanged
- **Verified UDF ISO output** — tsMuxeR 4+ `--bdmv-to-iso` preferred, UDF-checked temporary image moved into place only after validation

### Bug fixes (historical)
- **Brace-in-path crashes (H1)** — fixed `.format()` scope in path joining
- **HEVC passlog glob (H2)** — defensive glob for `.log` files instead of hardcoded `-0.log`
- **Argument validation** — added `--target` integer check and audio-bitrate format validation (`NNNk` or `NNN`)
- **Missing file guards** — `MovieObject.bdmv` copy now skips gracefully if file doesn't exist; no more fatal errors on incomplete discs
- **Resume parity (M5)** — audio track count verified on resume (matches extras behavior)
- **Branched-title detection (B8)** — warns if multi-clip titles have differing audio/subtitle track counts (seamless branching edge case)
- **Budget double-count (B9)** — main bitrate is now computed from the UNIQUE set of clips that will actually be encoded (sum of `duration_sec` over `main_clips`), not from summed per-playlist durations. Previously, seamless-branching titles with multiple playlists sharing the same clips (e.g. alternate cuts/angles) had their budgeted duration inflated (e.g. 3h30m instead of 1h51m), producing a too-low bitrate and a too-small ISO. `main_duration_str`/`main_duration_sec` now reflect encoded-clip runtime rather than summed-playlist runtime.
- **Early diagnosis (B7)** — script exits immediately if no main movie playlist is identified after classification (better error message than later phases)
- **TUI retry loop (B4)** — rejects unsupported source extensions early with helpful message, loops to let user retry
- **Budget read tolerance (C1)** — reads are now `|| true` to prevent early exit on truncated `.budget_values.txt`
- **Clip count reporting (C4)** — fixed zero-clip count display (was showing "1" for empty input)
- **ISO temp cleanup** — ISO mount points created in `/tmp` and cleaned up on exit (even on error)
