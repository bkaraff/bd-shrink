# bd_shrink.sh

Shrink BD50 Blu-ray backups to BD25 (or any target size) on Linux — producing BDMV folders or verified UDF Blu-ray ISOs, with menus preserved or movie-only.

A Linux-native alternative to BD Rebuilder that uses `ffmpeg` + `tsMuxeR` to re-encode Blu-ray content while keeping the original structure intact.

**Requires bash** and **python3** (stdlib only). All encoding runs in a single resumable Python process.

**Layout requirement:** the Python package directory `bd_shrink/` must remain next to `bd_shrink.sh`. Run it from a repository checkout (or symlink `bd_shrink.sh` into `PATH`) — copying just `bd_shrink.sh` to another directory will not work.

## Quick Start

```bash
# Show required dependencies and install commands (no source/output needed)
./bd_shrink.sh --install-deps

# Movie-only backup — fit on BD25
./bd_shrink.sh -s /path/to/BDMV -o /output/movie -t 23 --movie-only

# Full disc with menus — parent dir auto-names subfolder
./bd_shrink.sh -s /path/to/BDMV -o /mnt/nvme/ -t 23 -f

# Create a verified UDF Blu-ray ISO
./bd_shrink.sh -s /path/to/BDMV -o /output/movie --movie-only --iso

# Preview without encoding
./bd_shrink.sh -s /path/to/BDMV -o /tmp/test -n -f

# Help
./bd_shrink.sh -h
```

## Modes

### `--movie-only` (recommended)

Fresh BD authoring with `tsMuxeR`. Creates a clean BD structure with just the main movie, all audio tracks, PGS subtitles, and chapters. **Works on any disc** (IGS and BD-J menus alike).

The output is playable in software players and hardware Blu-ray players.

### Default (surgical replacement)

Preserves the original menus, `index.bdmv`, `MovieObject.bdmv`, and all playlist/CLIP metadata. Clips that need shrinking are re-encoded and replaced in place; menu and orphan clips are copied verbatim.

**Limitations:**
- Works best with IGS/HDMV (bitmap) menus
- BD-J (Java) discs emit a warning and are attempted, but should be tested carefully; some BD-J code depends on original CLPI metadata
- Multi-angle and complex seamless branching may fail
- Use `--movie-only` as the fallback for discs whose menus do not survive surgical replacement

## Audio & Subtitles

All audio tracks are preserved. By default audio is **passthrough (stream copy)**.

With `--reencode-audio`, lossless/non-Blu-ray codecs and tracks above target bitrate are re-encoded to AC3 (stereo/multichannel preserved, 48 kHz):

| Track | Codec | Bitrate |
|-------|-------|---------|
| Primary (main movie) | AC3 | 640 kbps (configurable via `--main-audio`) |
| Secondary/commentary (main movie) | AC3 | 128 kbps (configurable via `--commentary-ab`) |
| Extras | AC3 | 128 kbps (configurable via `--extras-ab`) |

Compatible lossy tracks (AC3/EAC3/DTS) at or below their target bitrate are still stream-copied; MPEG audio tracks are skipped. The same policy is used for budget estimates and for encoding.

PGS subtitle tracks are extracted and passed through as SUP streams. SRT subtitles are extracted but skipped when authoring the tsMuxeR playlist; DVD/VobSub subtitles are filtered out.

Movie-only mode carries the original chapter marks into the fresh playlist. Surgical mode retains the original playlist and chapter data.

## Space Budget

The script calculates the optimal video bitrate to fit everything within your target:

```
Target:           22.95 GiB (23500 MiB)
Safety margin:     2.0% (470 MiB)
Fixed overhead:    32 MiB
Mux overhead:      3.0%
Audio mode:        passthrough (copy)
Menus/orphans:    34.0 MiB
Extras original:  6689.0 MiB
Extras estimated: 1838.0 MiB
Main original:    40784.0 MiB
Main audio est:   576.0 MiB
Main subs est:    54.0 MiB
Main available:   19900.0 MiB
Main bitrate:     21.2 Mbps
Main duration:    2h0m
Estimated output: 23800.0 MiB
```

The main bitrate is finalized again after extras/audio/subtitles are extracted and measured on disk. If the original main clips already fit the remaining budget (surgical mode), they are copied untouched instead of re-encoded.

## Output

- **Folder**: Complete BDMV structure at the output path, with `BDMV/` and `CERTIFICATE/`. When `-o` points to an existing parent directory (e.g., `/mnt/nvme/`), the script creates a `<source-title>/` subdirectory inside it. The `.work` directory is a sibling (`<output>.work`) and is retained unless `--clean-work` is used.
- **ISO** (`--iso`): UDF Blu-ray ISO named after the source title (e.g., `<source-title>.iso`) containing only `BDMV/` and `CERTIFICATE/`; `.work` is never included. The ISO is written inside the output directory. tsMuxeR 4+ creates a UDF 2.50 image (`--bdmv-to-iso`); fallback `genisoimage`/`mkisofs` produces UDF 2.00. The image is written to a temporary sibling, verified with `file`, and moved into place only after UDF validation. Failure aborts the run, retains the BDMV folder, and leaves no unverified ISO at the final path.
- **Burn** (`--burn`): Burn output to BD-R after validation. Without `--iso`, `BDMV/` and `CERTIFICATE/` are piped through `genisoimage -udf` directly to `growisofs` (both required). With `--iso`, the verified ISO is burned with `growisofs`, falling back to `xorriso -as cdrecord` if `growisofs` is absent. The device is auto-detected unless `--burn-device` is given.

## File structure of a typical BD50

```
BDMV/
├── index.bdmv          ← Disc navigation (preserved in surgical mode)
├── MovieObject.bdmv    ← Menu logic (preserved in surgical mode)
├── PLAYLIST/
│   ├── 00000.mpls      ← Main movie
│   └── 00001.mpls      ← Alternate cut / extras
├── CLIPINF/            ← Metadata for each M2TS
├── STREAM/             ← The actual video/audio/subtitle streams
│   ├── 00000.m2ts      ← Main movie (25 GB)
│   ├── 00002.m2ts      ← Alternate version (17 GB)
│   ├── 00006.m2ts      ← Featurette (3.8 GB)
│   └── ...
├── BACKUP/             ← Copies of critical files
├── AUXDATA/            ← Fonts, sound effects for menus
└── BDJO/ or JAR/       ← BD-J Java menus (present = not ideal for surgical mode)
CERTIFICATE/
```

## Full Options

```
  -s, --source DIR|FILE       Source BDMV folder, parent folder, ISO image, or
                               video file (.mkv/.mp4/.m4v)
  -o, --output DIR            Output directory; an existing parent directory
                               gets a source-named subfolder
  -t, --target GIB            Target size in GiB, decimals allowed
                                (default: 22.95 GiB / 23500 MiB for BD25)
  --safety-margin PCT         Safety margin as % of target (default: 2, range 0-20)
  --overhead-mb MB            Fixed overhead in MiB (default: 32)
  --fixed-bitrate KBPS        Force main video bitrate (e.g. 15000 or 15000k;
                               bypasses budget)
  --fixed-crf NUM             Force main video CRF encode (0-51; size target not enforced)
  --movie-only                Movie-only backup (no menus, no extras, fresh BD;
                               implies --keep-one)
  --no-extras                 Skip extras in surgical mode; keep menus
  --keep-one                  Only keep the longest movie playlist
  --extras-scale WxH          Extras downscale resolution (default: 1280:720)
  --extras-crf NUM            Extras CRF value (default: 22)
  --main-preset NAME          x264/x265 preset for main movie (default: slow)
  --main-passes NUM           Main-movie VBR passes: 1 or 2 (default: 2)
  --codec CODEC               Video codec: h264 or hevc (default: h264)
  --reencode-audio            Re-encode lossless/oversized audio to AC3
                               (default: passthrough)
  --main-audio BITRATE        Main movie audio re-encode bitrate (default: 640k)
  --commentary-ab BITRATE     Commentary/secondary audio re-encode bitrate (default: 128k)
  --extras-ab BITRATE         Extras audio re-encode bitrate (default: 128k)
  --iso                       Create a verified UDF Blu-ray ISO
  --burn                      Burn output to BD-R after validation
  --burn-device DEV           Optical drive device path (auto-detected if omitted)
  --work DIR                  Working directory (default: <output>.work)
  --clean-work                Remove working directory on success
  --nice [N]                  Run encoder/rebuild at low CPU priority (default N=19)
  --tui                       Interactive TUI mode (requires gum)
  --install-deps              Show tools and install commands, then exit
  -f, --force                 Overwrite output if it exists
  -n, --dry-run               Show what would be done without encoding
  -h, --help                  Show this help
```

## Requirements

| Tool | Purpose |
|------|---------|
| `ffmpeg` / `ffprobe` | Encoding, stream probing, extraction |
| `tsMuxeR` | Blu-ray structure authoring (v2.7.0+; v4+ for UDF ISO output) |
| `bc` | Math calculations |
| `python3` | `bd_shrink/` Python package (MPLS parsing, budget, encoding) |
| `systemd-run` | Transient service management (part of systemd) |
| `file` | Verify `--iso` output is UDF (required when `--iso`) |
| `libbluray-utils` | Playback/testing helpers (`bd_info`, `bd_list_titles`) (optional) |
| `mount` | Mount ISO sources; falls back to `bsdtar` or `7z` (optional, `.iso` input) |
| `bsdtar` or `7z` | Extract ISO sources when mounting is unavailable (optional) |
| `growisofs` (from `dvd+rw-tools`) | BD-R burning with UDF bridge (optional, `--burn`) |
| `genisoimage` | Fallback UDF ISO writer for `--iso`; UDF creation for `growisofs` (optional, `--burn`) |
| `xorriso` | Burn fallback when `growisofs` is unavailable (optional, `--burn`) |
| `eject` (from `util-linux`) | Disc ejection after burn (optional, `--burn`) |
| `vlc` or `mpv` + `libbluray` | Playback / testing output before burning (optional) |

See [INSTALL.md](INSTALL.md) for setup instructions, or run `./bd_shrink.sh --install-deps` to check for missing tools.

## How It Works

1. **Inventory** — Parse all `.mpls` playlists (including SubPath clips), probe every unique `.m2ts` with `ffprobe`
2. **Classify** — Pick the largest long HD playlist as the main movie; identify extras, menus, and orphan clips
3. **Budget** — Pre-encode estimate for dry-run; after extras encoding and main audio/subtitle extraction, measure actual files and recalculate the main-video bitrate
4. **Encode** — Extras at 720p CRF (or `--extras-scale`/`--extras-crf`) and main movie single/two-pass VBR (or fixed CRF) with BD-compatible flags; original main video is copied untouched if it already fits the target
5. **Rebuild** — Either surgical replacement (keep menus) or fresh `tsMuxeR` authoring
6. **Validate** — Verify output exists, check `STREAM/`/`CLIPINF/` consistency, create and verify `--iso` if requested, and report actual output size vs target; burn when `--burn` is set

## License

MIT
