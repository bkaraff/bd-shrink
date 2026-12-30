#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob

VERSION="0.2.0"

SCRIPT_DIR="$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")"
PY_PKG_DIR="$SCRIPT_DIR/bd_shrink"

# ─── defaults ────────────────────────────────────────────────────────────────
TARGET_GIB=""
SAFETY_MARGIN="2"
FIXED_BITRATE=""
FIXED_CRF=""
REENC_AUDIO=false
TSMUXER_BIN=""
EXTRAS_SCALE="1280:720"
EXTRAS_AUDIO_BITRATE="128k"
EXTRAS_CRF=22
MAIN_PRESET="slow"
MAIN_AUDIO_BITRATE="640k"
COMMENTARY_AUDIO_BITRATE="128k"
MAIN_PASSES=2
OVERHEAD_MB=""
DRY_RUN=false
FORCE=false
KEEP_ONE=false
MOVIE_ONLY=false
OUTPUT_ISO=false
USE_TUI=false
INSTALL_DEPS=false
BURN=false
BURN_DEVICE=""
BURN_SPEED=""
CLEAN_WORK=false
OVERRIDE_MAIN_PLAYLISTS=""
OVERRIDE_EXTRAS=""
OVERRIDE_NOT_EXTRAS=""
OVERRIDE_MENUS=""
CODEC="h264"
NICE=0

# Default output directory when -o is omitted
MOVIES_DIR="${HOME}/Movies"

# Derive a clean title from the source path for auto-naming output
get_source_title() {
    local src="$1"
    if [[ -d "$src" ]]; then
        local dir="$src"
        dir="${dir%/}"                 # strip trailing slash
        [[ "$dir" == */BDMV ]] && dir="${dir%/BDMV}"
        dir="${dir%/}"                 # strip any remaining trailing slash
        local title="${dir##*/}"
        title="${title//:/ -}"
        printf '%s\n' "$title"
    elif [[ -f "$src" ]]; then
        local fname="${src##*/}"
        printf '%s\n' "${fname%.*}"
    else
        printf '%s\n' "output"
    fi
}

# Catppuccin Mocha true-color ANSI codes for TUI styling
CCTP_RESET=$'\e[0m'
CCTP_BLUE=$'\e[38;2;137;180;250m'       # #89b4fa accent
CCTP_GREEN=$'\e[38;2;166;227;161m'      # #a6e3a1
CCTP_YELLOW=$'\e[38;2;249;226;175m'     # #f9e2af
CCTP_RED=$'\e[38;2;243;139;168m'        # #f38ba8
CCTP_TEXT=$'\e[38;2;205;214;244m'       # #cdd6f4 foreground
CCTP_SUBTEXT1=$'\e[38;2;186;194;222m'   # #bac2de
CCTP_SUBTEXT0=$'\e[38;2;166;173;200m'   # #a6adc8
CCTP_OVERLAY1=$'\e[38;2;127;132;156m'   # #7f849c
CCTP_BOLD=$'\e[1m'

# ─── config / logging / source-root defaults ─────────────────────────────────
# Source root for TUI file browser persistence.
# Can be seeded via environment variable or saved to ~/.config/bd-shrink/source_root.
SOURCE_ROOT="${SOURCE_ROOT:-}"
CONFIG_DIR="${HOME}/.config/bd-shrink"
SOURCE_ROOT_FILE="${CONFIG_DIR}/source_root"
[[ -f "$SOURCE_ROOT_FILE" ]] && SOURCE_ROOT=$(<"$SOURCE_ROOT_FILE")

# Default log directory: /var/log/bd-shrink if writable without root,
# otherwise fall back to ~/.local/share/bd-shrink/logs.
if mkdir -p /var/log/bd-shrink 2>/dev/null && [[ -w /var/log/bd-shrink ]]; then
    LOG_DIR="/var/log/bd-shrink"
else
    LOG_DIR="${HOME}/.local/share/bd-shrink/logs"
    mkdir -p "$LOG_DIR"
fi
LOG_FILE="${LOG_DIR}/bd_shrink_$(date +%Y%m%d_%H%M%S).log"

# ─── helpers ─────────────────────────────────────────────────────────────────
die()  { echo "ERROR: $*" >&2; exit 1; }
warn() { echo "WARN:  $*" >&2; }
log()  { printf '[%02d:%02d:%02d] %s\n' $((SECONDS/3600)) $(((SECONDS%3600)/60)) $((SECONDS%60)) "$*"; }
info() { echo "       $*"; }

# Cleanup function for ISO mounts/extracts
cleanup_iso() {
    [[ -z "${ISO_MOUNT_POINT:-}" ]] && return 0
    [[ ! -e "$ISO_MOUNT_POINT" ]] && return 0
    
    # Try to unmount first (if mounted)
    if mountpoint -q "$ISO_MOUNT_POINT" 2>/dev/null; then
        umount "$ISO_MOUNT_POINT" 2>/dev/null || true
    fi
    
    # Clean up the mount/extract directory
    rm -rf "$ISO_MOUNT_POINT" 2>/dev/null || true
}

trap 'rc=$?; cleanup_iso; echo "FATAL: line $LINENO exit $rc" >&2' ERR

# Run ffmpeg via systemd-run --user --wait.
# The command runs as a transient systemd service, NOT as a child of bash.
# Even if the shell crashes, the service continues to completion.
# Use --pipe to forward output/error to caller's fds (for redirection/capture).
run_ff() {
     local nice_prop=()
     if [[ "${NICE:-0}" -gt 0 ]]; then
         nice_prop=(--property=Nice="$NICE")
     fi
     systemd-run --user --wait --pipe -q -u "bd_ff.${RANDOM}.$$" --setenv=PATH=/usr/local/bin:/usr/bin:/bin "${nice_prop[@]}" -- "$@"
}

usage() {
    cat <<EOF
bd_shrink.sh v${VERSION} — shrink BD50 → BD25 with menu preservation

Usage:  bd_shrink.sh [-s <source> -o <output>] [options]

When source/output are omitted and gum is available, an interactive TUI
is launched automatically. Pass --tui to force TUI mode even with args.

Required:
  -s, --source DIR|FILE   Source BDMV folder (must contain index.bdmv) or video file (.mkv/.mp4/.m4v)
  -o, --output DIR       Output directory (must not exist unless -f)

Options:
  -t, --target GIB       Target size in GiB, decimals allowed (default: 22.95 GiB / 23500 MiB for BD25)
  --safety-margin PCT    Safety margin as % of target (default: 2)
  --overhead-mb MB       Fixed overhead in MiB (default: auto/32)
  --fixed-bitrate KBPS   Force main video bitrate (e.g. 15000 or 15000k; bypasses budget)
  --fixed-crf NUM        Force main video CRF encode (size target not enforced)
  --no-extras            Skip extras entirely (movie-only backup)
  --keep-one             Only keep the longest movie playlist
  --extras-scale WxH     Extras downscale resolution (default: 1280:720)
  --extras-ab BITRATE    Extras audio bitrate (default: 128k)
  --extras-crf NUM       Extras CRF value (default: 22)
  --main-preset NAME     x264 preset for main movie (default: slow)
  --main-passes NUM       Number of VBR passes for main movie (1 or 2, default: 2)
  --reencode-audio       Re-encode lossless/oversized audio to AC3 (default: passthrough)
  --main-audio BITRATE   Main movie audio re-encode bitrate (default: 640k)
  --commentary-ab BITRATE Commentary/secondary audio bitrate (default: 128k)
  --movie-only           Movie-only backup (no menus, no extras, fresh BD author)
  --iso                  Output ISO instead of BDMV folder (works with any mode)
  -f, --force            Overwrite output directory if it exists
  -n, --dry-run          Show what would be done without encoding
  -w, --work DIR         Working directory (default: <output>.work)
      --tui              Interactive TUI mode (requires gum)
      --install-deps     Show required tools and install commands, then exit
      --burn              Burn output to BD-R after validation
      --burn-device DEV   Optical drive device path (auto-detected if omitted)
      --clean-work        Remove working directory on success
      --codec CODEC       Video codec: h264 or hevc (default: h264)
      --nice [N]          Run encoder/rebuild at low CPU priority (default N=19)
  -h, --help             Show this help
EOF
    exit 1
}

# Interactive TUI mode using charmbracelet/gum
run_tui() {
    command -v gum &>/dev/null || die "gum is required for --tui mode (https://github.com/charmbracelet/gum)"

    local orig_keep_one=$KEEP_ONE

    while true; do
        clear

        gum style --border double --align center --width 60 --padding "1 2" \
            --border-foreground "#89b4fa" --foreground "#cdd6f4" \
            "bd_shrink" "" "Shrink BD50 → BD25"
        # ── Source selection ──
        if [[ -z "$SOURCE" ]]; then
            gum style --foreground "#89b4fa" --bold "Select source"
            gum style --foreground "#cdd6f4" \
                "Choose the movie folder that contains the BDMV directory or video/ISO file."
            gum confirm --default=true --prompt.foreground "#89b4fa" \
                --affirmative "Continue" --negative "Exit" \
                "Continue to source selection?" || exit 0

            # Retry until a valid source is selected
            while true; do
                local selected=""

                # Quick-pick filter only if SOURCE_ROOT has recognizable movie folders/files
                if [[ -n "$SOURCE_ROOT" ]] && [[ -d "$SOURCE_ROOT" ]]; then
                    declare -a candidates=()
                    for d in "$SOURCE_ROOT"/*/; do
                        [[ -d "$d" ]] || continue
                        d="${d%/}"
                        local base="${d##*/}"
                        if [[ -f "$d/index.bdmv" ]] || [[ -f "$d/BDMV/index.bdmv" ]]; then
                            candidates+=("$base")
                        elif ls "$d"/*.mkv "$d"/*.mp4 "$d"/*.m4v "$d"/*.m2ts "$d"/*.ts "$d"/*.iso &>/dev/null; then
                            candidates+=("$base")
                        fi
                    done
                    for f in "$SOURCE_ROOT"/*.mkv "$SOURCE_ROOT"/*.mp4 "$SOURCE_ROOT"/*.m4v "$SOURCE_ROOT"/*.m2ts "$SOURCE_ROOT"/*.ts "$SOURCE_ROOT"/*.iso; do
                        [[ -f "$f" ]] && candidates+=("${f##*/}")
                    done

                    if [[ ${#candidates[@]} -gt 0 ]]; then
                        gum style --foreground "#7f849c" "Looking in: ${SOURCE_ROOT}"
                        local choice=$(printf '%s\n' "${candidates[@]}" \
                            | gum filter --header="SELECT SOURCE" --placeholder "Search sources (esc = browse file system)..." || true)
                        [[ -n "$choice" ]] && selected="$SOURCE_ROOT/$choice"
                    fi
                fi

                # Fall back to the file browser.
                if [[ -z "$selected" ]]; then
                    local start_dir="$SOURCE_ROOT"
                    [[ -z "$start_dir" || ! -d "$start_dir" ]] && start_dir="/data-nvme1"
                    [[ -z "$start_dir" || ! -d "$start_dir" ]] && start_dir="${HOME}"
                    selected=$(gum file --directory --cursor="▸ " "$start_dir" \
                        --header="SELECT SOURCE — ↑↓ move, → enter dir, ← go up, enter select") || exit 1
                fi

                # Detect the actual source inside the selected movie folder.
                local movie_folder=""
                if [[ -f "$selected/index.bdmv" ]]; then
                    SOURCE="$selected"
                    movie_folder="$(dirname "$selected")"
                elif [[ -f "$selected/BDMV/index.bdmv" ]]; then
                    SOURCE="$selected/BDMV"
                    movie_folder="$selected"
                elif [[ -f "$selected" ]]; then
                    SOURCE="$selected"
                    movie_folder="$(dirname "$selected")"
                    MOVIE_ONLY=true
                else
                    declare -a found_bdmv
                    found_bdmv=("$selected"/*/BDMV)
                    if [[ -n "${found_bdmv[0]:-}" ]] && [[ -f "${found_bdmv[0]}/index.bdmv" ]]; then
                        SOURCE="${found_bdmv[0]}"
                        movie_folder="$(dirname "${found_bdmv[0]}")"
                    fi
                fi

                # If no BDMV, look for a video/ISO file directly inside the selected folder.
                if [[ -z "$SOURCE" ]]; then
                    local videos=("$selected"/*.mkv "$selected"/*.mp4 "$selected"/*.m4v "$selected"/*.m2ts "$selected"/*.ts "$selected"/*.iso)
                    if [[ -n "${videos[0]:-}" ]]; then
                        SOURCE="${videos[0]}"
                        movie_folder="$selected"
                        MOVIE_ONLY=true
                    fi
                fi

                 if [[ -n "$SOURCE" ]]; then
                     # Validate that video/ISO files have supported extensions
                     if [[ -f "$SOURCE" ]] && ! [[ "${SOURCE,,}" =~ \.(mkv|mp4|m4v|iso)$ ]]; then
                         warn "Unsupported file format: ${SOURCE##*/}"
                         warn "Supported: .mkv, .mp4, .m4v, .iso (or BDMV folders)"
                         SOURCE=""  # reset so we loop and retry
                     else
                         break  # valid source found
                     fi
                 fi

                warn "No BDMV or video file found directly under: $selected"
                warn "Browse deeper and select the folder containing BDMV/ or a video file."
                SOURCE_ROOT="$selected"  # next browser starts here
            done

            # Remember the parent of the movie folder as SOURCE_ROOT.
            if [[ -n "$movie_folder" ]]; then
                SOURCE_ROOT="$(dirname "$movie_folder")"
                mkdir -p "$CONFIG_DIR"
                printf '%s\n' "$SOURCE_ROOT" > "$SOURCE_ROOT_FILE"
            fi
        fi

        # ── Output ──
        if [[ -z "$OUTPUT" ]]; then
            local source_title=$(get_source_title "$SOURCE")
            local default_out="${MOVIES_DIR}/${source_title}"
            local out_choice=$(printf '%s\n' \
                    "Use default: $default_out" \
                    "Browse for folder..." \
                    "Type custom path..." \
                | gum choose --limit=1 --height=3 --header="SELECT OUTPUT" || true)
            case "$out_choice" in
                *Browse*)
                    local start_dir="$MOVIES_DIR"
                    [[ -d "$start_dir" ]] || start_dir="${HOME}"
                    OUTPUT=$(gum file --directory --cursor="▸ " "$start_dir" \
                        --header="SELECT OUTPUT FOLDER — ↑↓ move, → enter dir, ← go up, enter select") || OUTPUT="$default_out"
                    ;;
                *Type*)
                    OUTPUT=$(gum input --placeholder "$default_out" --prompt "Output: ") || OUTPUT="$default_out"
                    ;;
                *)
                    OUTPUT="$default_out"
                    ;;
            esac
            [[ -z "$OUTPUT" ]] && OUTPUT="$default_out"
        fi

        # ── Mode (Full disc vs Movie-only) ──
        local mode_default="Full disc (keep menus, extras)"
        $MOVIE_ONLY && mode_default="Movie-only (no menus, fresh BD)"

        local mode_choice=$(printf '%s\n' \
                "Full disc (keep menus, extras)" \
                "Movie-only (no menus, fresh BD)" \
            | gum choose --limit=1 --height=2 \
                --header="SELECT MODE" --selected="$mode_default" || true)

        if [[ "$mode_choice" == *Movie-only* ]]; then
            MOVIE_ONLY=true
            KEEP_ONE=true
        elif [[ "$mode_choice" == *Full* ]]; then
            MOVIE_ONLY=false
            KEEP_ONE=$orig_keep_one
        fi

        # ── Output format (Folder vs ISO) ──
        local iso_option_default="Folder (BDMV)"
        $OUTPUT_ISO && iso_option_default="ISO (.iso file)"

        local iso_option_choice=$(printf '%s\n' \
                "Folder (BDMV)" \
                "ISO (.iso file)" \
            | gum choose --limit=1 --height=2 \
                --header="OUTPUT FORMAT" --selected="$iso_option_default" || true)

        if [[ "$iso_option_choice" == *ISO* ]]; then
            OUTPUT_ISO=true
        elif [[ "$iso_option_choice" == *Folder* ]]; then
            OUTPUT_ISO=false
        fi

        # ── Codec ──
        local codec_default="h264 (AVC, BD-compatible)"
        [[ "$CODEC" == "hevc" ]] && codec_default="hevc (x265, slower)"

        local codec_choice=$(printf '%s\n' \
                "h264 (AVC, BD-compatible)" \
                "hevc (x265, slower)" \
            | gum choose --limit=1 --height=2 \
                --header="VIDEO CODEC" --selected="$codec_default" || true)

        if [[ "$codec_choice" == *hevc* ]]; then
            CODEC="hevc"
        elif [[ "$codec_choice" == *h264* ]]; then
            CODEC="h264"
        fi

        # ── Encoding speed ──
        local speed_profile="Quality (slow, 2-pass)"
        if [[ "$MAIN_PRESET" == "medium" ]] && [[ "$MAIN_PASSES" == 1 ]]; then
            speed_profile="Fast (medium, 1-pass)"
        elif [[ "$MAIN_PRESET" == "fast" ]] && [[ "$MAIN_PASSES" == 1 ]]; then
            speed_profile="Quick (fast, 1-pass)"
        elif [[ "$MAIN_PRESET" == "slower" ]] && [[ "$MAIN_PASSES" == 2 ]]; then
            speed_profile="Max Quality (slower, 2-pass)"
        elif [[ "$MAIN_PRESET" == "veryslow" ]] && [[ "$MAIN_PASSES" == 2 ]]; then
            speed_profile="Extreme (veryslow, 2-pass)"
        fi

        local speed_choice=$(printf '%s\n' \
                "Quality (slow, 2-pass)" \
                "Fast (medium, 1-pass)" \
                "Quick (fast, 1-pass)" \
                "Max Quality (slower, 2-pass)" \
                "Extreme (veryslow, 2-pass)" \
            | gum choose --limit=1 --height=5 \
                --header="ENCODING SPEED" --selected="$speed_profile" || true)

        if [[ -n "$speed_choice" ]]; then
            case "$speed_choice" in
                *Quality*) MAIN_PRESET="slow"; MAIN_PASSES=2 ;;
                *Fast*)    MAIN_PRESET="medium"; MAIN_PASSES=1 ;;
                *Quick*)   MAIN_PRESET="fast"; MAIN_PASSES=1 ;;
                *Max*)     MAIN_PRESET="slower"; MAIN_PASSES=2 ;;
                *Extreme*) MAIN_PRESET="veryslow"; MAIN_PASSES=2 ;;
            esac
        fi

        # ── Additional options ──
        local opt_labels=() opt_selected=()
        if [[ -d "$OUTPUT" ]]; then
            opt_labels+=("Overwrite existing output")
            $FORCE && opt_selected+=("Overwrite existing output")
        fi

        if [[ ${#opt_labels[@]} -gt 0 ]]; then
            local selected_str=$(IFS=,; echo "${opt_selected[*]}")
            local choose_flags=(--no-limit --height=${#opt_labels[@]} --header="SELECT OPTIONS")
            [[ -n "$selected_str" ]] && choose_flags+=(--selected="$selected_str")
            local chosen=$(printf '%s\n' "${opt_labels[@]}" \
                | gum choose "${choose_flags[@]}" || true)

            if [[ -n "$chosen" ]]; then
                FORCE=false
                if [[ "$chosen" == *Overwrite* ]]; then FORCE=true; fi
            fi
        fi

        # ── Summary ──
        local source_size
        if [[ -d "$SOURCE" ]]; then
            source_size=$(du -sh "$SOURCE" 2>/dev/null | cut -f1)
        elif [[ -f "$SOURCE" ]]; then
            source_size=$(du -h "$SOURCE" 2>/dev/null | cut -f1)
        else
            source_size="unknown"
        fi

        local c_movie="${CCTP_RED}"
        $MOVIE_ONLY && c_movie="${CCTP_GREEN}"
        local iso_label="Folder"
        $OUTPUT_ISO && iso_label="ISO"

        gum style --border rounded --padding "1 2" --width 64 \
            --margin "1 0" --border-foreground "#89b4fa" \
            "${CCTP_BLUE}${CCTP_BOLD}  ▶ Ready to start${CCTP_RESET}" \
            "" \
            "${CCTP_SUBTEXT1}  Source:${CCTP_RESET}      ${CCTP_TEXT}${SOURCE}${CCTP_RESET}" \
            "${CCTP_SUBTEXT1}  Source size:${CCTP_RESET} ${CCTP_TEXT}${source_size}${CCTP_RESET}" \
            "${CCTP_SUBTEXT1}  Output:${CCTP_RESET}      ${CCTP_TEXT}${OUTPUT}${CCTP_RESET}" \
            "${CCTP_SUBTEXT1}  Movie-only:${CCTP_RESET}  ${c_movie}${MOVIE_ONLY}${CCTP_RESET}" \
            "${CCTP_SUBTEXT1}  Format:${CCTP_RESET}      ${CCTP_TEXT}${iso_label}${CCTP_RESET}" \
            "${CCTP_SUBTEXT1}  Speed:${CCTP_RESET}       ${CCTP_TEXT}${MAIN_PRESET}, ${MAIN_PASSES}-pass${CCTP_RESET}"

        local action=$(gum choose --height=5 \
            --header="SELECT ACTION" \
            "Start" "Edit source" "Edit output" "Edit options" "Cancel" || true)
        case "$action" in
            Start) break ;;
            "Edit source") SOURCE=""; continue ;;
            "Edit output") OUTPUT=""; continue ;;
            "Edit options") continue ;;
            *) exit 0 ;;
        esac
    done
}

show_install_deps() {
    # Detect required and optional tools, print install commands for missing ones.
    # Does NOT auto-install anything — just tells the user what to run.
    local found=0 missing=0

    echo "bd_shrink.sh — dependency check"
    echo ""

    # ── Required tools ──────────────────────────────────────────────────────
    echo "Required tools:"
    echo ""

    # ffmpeg / ffprobe (usually from the same package)
    local ffmpeg_ok=true
    command -v ffmpeg &>/dev/null || ffmpeg_ok=false
    command -v ffprobe &>/dev/null || ffmpeg_ok=false
    if $ffmpeg_ok; then
        echo "  ✓ ffmpeg + ffprobe"
        ((++found))
    else
        echo "  ✗ ffmpeg / ffprobe"
        echo "    sudo dnf install ffmpeg"
        echo "    Note: ffmpeg requires the rpmfusion-free repo."
        echo "    Enable it: sudo dnf install rpmfusion-free-release"
        ((++missing))
    fi

    # tsMuxeR (portable GitHub binary)
    if command -v tsMuxeR &>/dev/null || [[ -x "$HOME/.local/bin/tsMuxeR" ]]; then
        echo "  ✓ tsMuxeR"
        ((++found))
    else
        echo "  ✗ tsMuxeR"
        echo "    Download the Linux x86_64 CLI ZIP from:"
        echo "    https://github.com/teaching-droid/tsMuxer/releases"
        echo "    Verify its adjacent .sha256 file and place tsMuxeR in ~/.local/bin/"
        ((++missing))
    fi

    # bc
    if command -v bc &>/dev/null; then
        echo "  ✓ bc"
        ((++found))
    else
        echo "  ✗ bc"
        echo "    sudo dnf install bc"
        ((++missing))
    fi

    # python3 + stdlib modules
    if command -v python3 &>/dev/null && python3 -c "import json, struct, os, sys" 2>/dev/null; then
        echo "  ✓ python3 (with json, struct, os, sys)"
        ((++found))
    else
        echo "  ✗ python3"
        echo "    sudo dnf install python3"
        ((++missing))
    fi

    # systemd-run (should always be present)
    if command -v systemd-run &>/dev/null; then
        echo "  ✓ systemd-run"
        ((++found))
    else
        echo "  ✗ systemd-run"
        echo "    sudo dnf install systemd"
        ((++missing))
    fi

    echo ""
    echo "Optional tools:"
    echo ""

    # gum (TUI mode)
    if command -v gum &>/dev/null; then
        echo "  ✓ gum  (TUI mode)"
    else
        echo "  ✗ gum  (TUI mode) — sudo dnf install gum"
    fi

    # file (--iso UDF verification)
    if command -v file &>/dev/null; then
        echo "  ✓ file  (--iso UDF verification)"
    else
        echo "  ✗ file  (--iso UDF verification) — sudo dnf install file"
    fi

    # genisoimage (fallback --iso writer, --burn UDF filesystem)
    if command -v genisoimage &>/dev/null; then
        echo "  ✓ genisoimage  (fallback --iso writer, --burn UDF)"
    else
        echo "  ✗ genisoimage  (fallback --iso writer, --burn) — sudo dnf install genisoimage"
    fi

    # xorriso (burn fallback only; not a Blu-ray UDF ISO writer)
    if command -v xorriso &>/dev/null; then
        echo "  ✓ xorriso  (--burn fallback)"
    else
        echo "  ✗ xorriso  (--burn fallback) — sudo dnf install xorriso"
    fi

    # growisofs (--burn, preferred for UDF bridge)
    if command -v growisofs &>/dev/null; then
        echo "  ✓ growisofs  (--burn, from dvd+rw-tools)"
    else
        echo "  ✗ growisofs  (--burn) — sudo dnf install dvd+rw-tools"
    fi

    # eject (--burn, disc ejection after verification)
    if command -v eject &>/dev/null; then
        echo "  ✓ eject  (--burn)"
    else
        echo "  ✗ eject  (--burn) — part of util-linux (usually pre-installed on Linux; not needed on macOS)"
    fi

    # Playback tools (vlc / mpv + libbluray)
    if command -v vlc &>/dev/null || command -v mpv &>/dev/null; then
        echo "  ✓ vlc / mpv  (playback)"
    else
        echo "  - vlc / mpv  (playback) — sudo dnf install vlc (or mpv)"
    fi

    echo ""
    echo "Summary: ${found} of $((found + missing)) required tools found."
    if [[ ${missing} -gt 0 ]]; then
        echo "Install the missing tools using the commands above, then re-run this script."
    fi

    exit 0
}

check_deps() {
    if [[ ! -d "$PY_PKG_DIR" || ! -f "$PY_PKG_DIR/mpls.py" ]]; then
        die "Python package directory missing: $PY_PKG_DIR — keep bd_shrink/ next to bd_shrink.sh (or invoke via a symlink to it)"
    fi
    local missing=()
    TSMUXER_BIN="$(command -v tsMuxeR 2>/dev/null || true)"
    if [[ -z "$TSMUXER_BIN" && -x "$HOME/.local/bin/tsMuxeR" ]]; then
        TSMUXER_BIN="$HOME/.local/bin/tsMuxeR"
    fi
    if [[ -n "$TSMUXER_BIN" ]]; then
        TSMUXER_BIN="$(readlink -f -- "$TSMUXER_BIN")"
    else
        missing+=(tsMuxeR)
    fi
    for cmd in ffmpeg ffprobe bc python3; do
        command -v "$cmd" &>/dev/null || missing+=("$cmd")
    done
    if [[ ${#missing[@]} -gt 0 ]]; then
        die "Missing required tools: ${missing[*]}"
    fi
    if $OUTPUT_ISO && ! command -v file &>/dev/null; then
        die "--iso requires the 'file' utility to verify the created image is UDF-formatted"
    fi
    if ! python3 -c "import json, struct, os, sys" 2>/dev/null; then
        die "Python3 missing standard library modules"
    fi
}

iso_fail() {
    [[ -n "${ISO_TMP:-}" ]] && rm -f -- "$ISO_TMP" 2>/dev/null || true
    die "$1 — BDMV folder retained at: $DST"
}

burn_output() {
    # Burn BDMV to BD-R. Two modes:
    #   --iso: burn from pre-created ISO file (for archival + burn)
    #   no --iso: pipe genisoimage -udf directly to growisofs (no temp ISO)

    local burn_dev="$BURN_DEVICE"

    # ── Auto-detect burn device if not specified ────────────────────────────
    if [[ -z "$burn_dev" ]]; then
        for dev in /dev/sr*; do
            if [[ -b "$dev" ]]; then
                burn_dev="$dev"
                break
            fi
        done
        if [[ -z "$burn_dev" ]]; then
            die "No optical drive found. Use --burn-device to specify one (e.g., /dev/sr0)"
        fi
    fi

    # ── Validate burn device ─────────────────────────────────────────────────
    if [[ ! -b "$burn_dev" ]]; then
        die "Burn device not found or not a block device: $burn_dev"
    fi

    # ── Burn from ISO (--iso mode) or direct pipe ───────────────────────────
    if $OUTPUT_ISO; then
        # Burn from pre-created ISO file
        if [[ ! -f "$ISO_OUT" ]]; then
            die "No ISO file found for burning (expected: $ISO_OUT)"
        fi
        log "Burning ISO to $burn_dev..."
        local growisofs_bin
        growisofs_bin="$(command -v growisofs 2>/dev/null || true)"
        if [[ -n "$growisofs_bin" ]]; then
            run_ff "$growisofs_bin" -dvd-compat -Z "${burn_dev}=${ISO_OUT}" || {
                die "Burn failed with growisofs"
            }
        else
            warn "growisofs not found — falling back to xorriso cdrecord (no UDF bridge)."
            warn "Some standalone BD players may not read this disc."
            run_ff xorriso -as cdrecord -v -sao dev="$burn_dev" "$ISO_OUT" || {
                die "Burn failed with xorriso"
            }
        fi
    else
        # Direct pipe: genisoimage -udf → growisofs, no temp ISO
        local growisofs_bin genisoimage_bin
        growisofs_bin="$(command -v growisofs 2>/dev/null || true)"
        genisoimage_bin="$(command -v genisoimage 2>/dev/null || true)"
        if [[ -z "$growisofs_bin" ]]; then
            die "growisofs is required for --burn (install: sudo dnf install dvd+rw-tools)"
        fi
        if [[ -z "$genisoimage_bin" ]]; then
            die "genisoimage is required for --burn (install: sudo dnf install genisoimage)"
        fi
        log "Piping to $burn_dev via growisofs (no temp ISO)..."
        # Only stream BDMV/CERTIFICATE to the drive, not .work or other siblings
        run_ff env MKISOFS="$genisoimage_bin" "$growisofs_bin" -dvd-compat -Z "$burn_dev" -udf -allow-limited-size -V "$ISO_LABEL" \
            -graft-points BDMV="$DST/BDMV" CERTIFICATE="$DST/CERTIFICATE" || {
            die "Burn failed with growisofs"
        }
    fi

    # ── Eject ────────────────────────────────────────────────────────────────
    log "Ejecting $burn_dev..."
    eject "$burn_dev" 2>/dev/null || true
}

# ─── arg parsing ─────────────────────────────────────────────────────────────
SOURCE=""
OUTPUT=""
WORK_DIR=""
NO_EXTRAS=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        -s|--source)       SOURCE="$2"; shift 2 ;;
        -o|--output)       OUTPUT="$2"; shift 2 ;;
        -t|--target)       TARGET_GIB="$2"; shift 2 ;;
        --safety-margin)   SAFETY_MARGIN="$2"; shift 2 ;;
        --overhead-mb)     OVERHEAD_MB="$2"; shift 2 ;;
        --fixed-bitrate)   FIXED_BITRATE="$2"; shift 2 ;;
        --fixed-crf)       FIXED_CRF="$2"; shift 2 ;;
        --no-extras)       NO_EXTRAS=true; shift ;;
        --keep-one)        KEEP_ONE=true; shift ;;
        --extras-scale)    EXTRAS_SCALE="$2"; shift 2 ;;
        --extras-ab)       EXTRAS_AUDIO_BITRATE="$2"; shift 2 ;;
        --extras-crf)      EXTRAS_CRF="$2"; shift 2 ;;
        --main-preset)     MAIN_PRESET="$2"; shift 2 ;;
        --main-passes)     MAIN_PASSES="$2"; shift 2 ;;
        --reencode-audio)  REENC_AUDIO=true; shift ;;
        --main-audio)      MAIN_AUDIO_BITRATE="$2"; shift 2 ;;
        --commentary-ab)   COMMENTARY_AUDIO_BITRATE="$2"; shift 2 ;;
        --movie-only)      MOVIE_ONLY=true; shift ;;
        --iso)             OUTPUT_ISO=true; shift ;;
        -f|--force)        FORCE=true; shift ;;
        -n|--dry-run)      DRY_RUN=true; shift ;;
        -w|--work)         WORK_DIR="$2"; shift 2 ;;
        --tui)             USE_TUI=true; shift ;;
        --install-deps)    INSTALL_DEPS=true; shift ;;
        --burn)            BURN=true; shift ;;
        --burn-device)     BURN_DEVICE="$2"; shift 2 ;;
        --clean-work)      CLEAN_WORK=true; shift ;;
        --codec)           CODEC="$2"; shift 2 ;;
        --nice)
            if [[ -n "${2:-}" && ! "$2" =~ ^- ]]; then
                NICE="$2"; shift 2
            else
                NICE=19; shift
            fi
            ;;
        -h|--help)         usage ;;
        *)                 die "Unknown option: $1" ;;
    esac
done

# Validate codec
[[ "$CODEC" =~ ^(h264|hevc)$ ]] || die "Invalid --codec $CODEC — use h264 or hevc"

# Validate target GiB (must be at least 1 GiB to avoid nonsensical budgets)
if [[ -n "$TARGET_GIB" ]]; then
    [[ "$TARGET_GIB" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "Invalid --target $TARGET_GIB — must be a positive number (GiB)"
    awk -v t="$TARGET_GIB" 'BEGIN { exit !(t >= 1) }' || die "Invalid --target $TARGET_GIB — must be at least 1 GiB"
fi

# Validate safety margin percentage
[[ "$SAFETY_MARGIN" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "Invalid --safety-margin $SAFETY_MARGIN — must be a percentage (0-20)"
awk -v m="$SAFETY_MARGIN" 'BEGIN { exit !(m >= 0 && m <= 20) }' || die "Invalid --safety-margin $SAFETY_MARGIN — must be between 0 and 20"

# Validate optional fixed overhead
if [[ -n "$OVERHEAD_MB" ]]; then
    [[ "$OVERHEAD_MB" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "Invalid --overhead-mb $OVERHEAD_MB — must be a non-negative number (MiB)"
fi

# Validate fixed bitrate/CRF overrides
if [[ -n "$FIXED_BITRATE" ]]; then
    [[ "$FIXED_BITRATE" =~ ^[1-9][0-9]*k?$ ]] || die "Invalid --fixed-bitrate $FIXED_BITRATE — use kbps, e.g. 15000 or 15000k"
fi
if [[ -n "$FIXED_CRF" ]]; then
    [[ "$FIXED_CRF" =~ ^[0-9]+$ ]] || die "Invalid --fixed-crf $FIXED_CRF — must be an integer 0-51"
    [[ "$FIXED_CRF" -le 51 ]] || die "Invalid --fixed-crf $FIXED_CRF — must be an integer 0-51"
fi

# Validate audio bitrate arguments
[[ "$MAIN_AUDIO_BITRATE" =~ ^[0-9]+k?$ ]] || die "Invalid --main-audio $MAIN_AUDIO_BITRATE — use format: 640k or 640"
[[ "$MAIN_PASSES" == 1 || "$MAIN_PASSES" == 2 ]] || die "Invalid --main-passes $MAIN_PASSES — must be 1 or 2"
[[ "$EXTRAS_AUDIO_BITRATE" =~ ^[0-9]+k?$ ]] || die "Invalid --extras-ab $EXTRAS_AUDIO_BITRATE — use format: 128k or 128"
[[ "$COMMENTARY_AUDIO_BITRATE" =~ ^[0-9]+k?$ ]] || die "Invalid --commentary-ab $COMMENTARY_AUDIO_BITRATE — use format: 128k or 128"

# Validate nice value
[[ "$NICE" =~ ^[0-9]+$ ]] || die "Invalid --nice value $NICE — must be a non-negative integer"
[[ "$NICE" -le 19 ]] || die "Invalid --nice value $NICE — must be 0-19"

# Validate override playlist names (comma-separated 5-digit decimal names, .mpls optional)
for override_list in "$OVERRIDE_MAIN_PLAYLISTS" "$OVERRIDE_EXTRAS" "$OVERRIDE_NOT_EXTRAS" "$OVERRIDE_MENUS"; do
    if [[ -n "$override_list" ]]; then
        for pl_name in $(echo "$override_list" | tr ',' '\n'); do
            [[ "$pl_name" =~ ^[0-9]{5}(\.mpls)?$ ]] || die "Invalid playlist name: $pl_name — must be 5 decimal digits, optionally with .mpls (e.g., 00000 or 00000.mpls)"
        done
    fi
done

# Validate burn speed
if [[ -n "$BURN_SPEED" ]]; then
    [[ "$BURN_SPEED" =~ ^[0-9]+$ ]] || die "Invalid --burn-speed $BURN_SPEED — must be a positive integer"
fi

# --install-deps: show dependency info and exit (no source/output required)
if $INSTALL_DEPS; then
    show_install_deps
fi

# Launch interactive TUI if requested, or if required args are missing and we
# have an interactive terminal with gum available.
if $USE_TUI || { [[ -z "$SOURCE" || -z "$OUTPUT" ]] && [[ -t 1 ]] && command -v gum &>/dev/null; }; then
    USE_TUI=true
    run_tui
fi

# Derive codec-specific variables (after TUI, which may have changed CODEC)
if [[ "$CODEC" == "hevc" ]]; then
    VIDEO_EXT="hevc"
    TRACK_ARG=""
    MUX_VIDEO_TYPE="V_MPEGH/ISO/HEVC"
else
    VIDEO_EXT="h264"
    TRACK_ARG=""
    MUX_VIDEO_TYPE="V_MPEG4/ISO/AVC"
fi

# Auto-derive output path from source if not provided
if [[ -z "$OUTPUT" ]]; then
    source_title=$(get_source_title "$SOURCE")
    OUTPUT="${MOVIES_DIR}/${source_title}"
    log "Output not specified — defaulting to ${OUTPUT}"
fi

# --movie-only implies --keep-one (only the first main playlist is encoded)
if $MOVIE_ONLY; then
    KEEP_ONE=true
fi

[[ -z "$SOURCE" ]] && die "Source folder required (-s)"

MKV_INPUT=false
ISO_INPUT=false
ISO_MOUNT_POINT=""

# Check for ISO input file
if [[ -f "$SOURCE" ]] && [[ "${SOURCE,,}" =~ \.iso$ ]]; then
    ISO_INPUT=true
    # Create a temporary mount point for the ISO
    ISO_MOUNT_POINT=$(mktemp -d "/tmp/bd_shrink_iso.XXXXXX")
    
    # Try to mount the ISO (read-only)
    if ! mount -o loop,ro "$SOURCE" "$ISO_MOUNT_POINT" 2>/dev/null; then
        # Fallback: try extracting with bsdtar or 7z
        if command -v bsdtar &>/dev/null; then
            log "Extracting ISO with bsdtar..."
            bsdtar -xf "$SOURCE" -C "$ISO_MOUNT_POINT" 2>/dev/null || die "Failed to extract ISO file"
        elif command -v 7z &>/dev/null; then
            log "Extracting ISO with 7z..."
            7z x "$SOURCE" -o"$ISO_MOUNT_POINT" -y >/dev/null 2>&1 || die "Failed to extract ISO file"
        else
            rm -rf "$ISO_MOUNT_POINT"
            die "Cannot mount or extract ISO. Install bsdtar or 7z, or use --mount to pre-mount the ISO"
        fi
    fi
    
    # Find BDMV folder inside extracted/mounted ISO
    if [[ -d "$ISO_MOUNT_POINT/BDMV" ]]; then
        SOURCE="$ISO_MOUNT_POINT/BDMV"
        log "ISO extracted/mounted: $SOURCE"
    elif [[ -d "$ISO_MOUNT_POINT/VIDEO_TS" ]]; then
        die "DVD structure detected (VIDEO_TS), not Blu-ray (BDMV). This tool only handles BD discs."
    else
        rm -rf "$ISO_MOUNT_POINT"
        die "No BDMV folder found inside ISO file"
    fi
elif [[ -f "$SOURCE" ]] && [[ "${SOURCE,,}" =~ \.(mkv|mp4|m4v)$ ]]; then
    MKV_INPUT=true
    MOVIE_ONLY=true
fi

# Auto-detect BDMV inside a parent directory, or video file inside a directory
if [[ -d "$SOURCE" ]] && [[ ! -f "$SOURCE/index.bdmv" ]] && ! $MKV_INPUT; then
    if [[ -f "$SOURCE/BDMV/index.bdmv" ]]; then
        SOURCE="$SOURCE/BDMV"
        log "Auto-detected BDMV at: $SOURCE"
    else
        detected=false
        for bdmv_candidate in "$SOURCE"/*/BDMV/index.bdmv; do
            [[ -f "$bdmv_candidate" ]] || continue
            SOURCE="${bdmv_candidate%/index.bdmv}"
            log "Auto-detected BDMV at: $SOURCE"
            detected=true
            break
        done
        if ! $detected; then
            for vid in "$SOURCE"/*.mkv "$SOURCE"/*.mp4 "$SOURCE"/*.m4v; do
                [[ -f "$vid" ]] || continue
                SOURCE="$vid"
                MKV_INPUT=true
                log "Auto-detected video file: $SOURCE"
                break
            done
        fi
    fi
fi

if [[ ! -d "$SOURCE" ]] && ! $MKV_INPUT && ! $ISO_INPUT; then
    die "Source must be a BDMV folder (with index.bdmv), video file (.mkv/.mp4/.m4v), or ISO image (.iso)"
fi

if ! $MKV_INPUT; then
    [[ ! -f "$SOURCE/index.bdmv" ]] && die "Source must contain index.bdmv (point to the BDMV folder)"
    [[ ! -d "$SOURCE/PLAYLIST" ]] && die "Source must contain PLAYLIST/ directory"
    [[ ! -d "$SOURCE/STREAM" ]] && die "Source must contain STREAM/ directory"
fi

# If OUTPUT points to an existing parent directory (not already a BD output),
# create/use a source-named subdirectory so the actual output is self-contained
# and the work directory remains a sibling in the output root.
if [[ -d "$OUTPUT" ]] && [[ ! -d "$OUTPUT/BDMV" ]]; then
    source_title=$(get_source_title "$SOURCE")
    output_candidate="${OUTPUT%/}/${source_title}"
    OUTPUT="$output_candidate"
    if [[ -e "$OUTPUT" ]]; then
        log "Output directory is a parent folder — using existing ${OUTPUT}"
    else
        log "Output directory is a parent folder — creating ${OUTPUT}"
    fi
fi

if [[ -e "$OUTPUT" ]] && ! $FORCE; then
    die "Output directory exists. Use -f to overwrite."
fi

check_deps

if [[ -z "$WORK_DIR" ]]; then
    WORK_DIR="${OUTPUT}.work"
fi
mkdir -p "$WORK_DIR"

# Start logging to file while still printing to terminal
mkdir -p "$LOG_DIR"
exec > >(tee -a "$LOG_FILE" "$WORK_DIR/bd_shrink.log") 2>&1
log "Logging to $LOG_FILE"

# Detect BD-J
HAS_BDJ=false
if ! $MOVIE_ONLY && ! $MKV_INPUT && [[ -d "$SOURCE/BDJO" || -d "$SOURCE/JAR" ]]; then
    HAS_BDJ=true
    warn "BD-J (Java) menus detected. Menu preservation may fail on this disc."
    warn "Proceeding anyway, but test the output carefully in a software player first."
fi

# ─── Phase 1: Inventory ──────────────────────────────────────────────────────

log "Phase 1: Scanning BD structure..."


INVENTORY_FILE="$WORK_DIR/inventory.json"

if $MKV_INPUT; then
    # Single-file video: create synthetic playlists.json with single clip "00000"
    python3 "$PY_PKG_DIR/probe.py" mkv-playlists "$SOURCE" > "$WORK_DIR/playlists.json"
else
    python3 "$PY_PKG_DIR/mpls.py" "$SOURCE/PLAYLIST" > "$WORK_DIR/playlists.json"
fi

# Probe all unique clips
all_clips=$(python3 "$PY_PKG_DIR/probe.py" list-clips "$WORK_DIR")

clip_count=$(echo "$all_clips" | wc -l)
[[ -z "$all_clips" ]] && clip_count=0
log "Found $clip_count unique M2TS clips"

# Convert bash booleans to Python-safe strings
if $KEEP_ONE; then PY_KEEP_ONE="True"; else PY_KEEP_ONE="False"; fi
if $MOVIE_ONLY; then PY_MOVIE_ONLY="True"; else PY_MOVIE_ONLY="False"; fi
if $NO_EXTRAS; then PY_NO_EXTRAS="True"; else PY_NO_EXTRAS="False"; fi
if $FORCE; then PY_FORCE="True"; else PY_FORCE="False"; fi

CLIPS_DIR="$WORK_DIR/clips"
mkdir -p "$CLIPS_DIR"

if $MKV_INPUT; then
    # Single-file video: ffprobe the source file directly as clip "00000"
    python3 "$PY_PKG_DIR/probe.py" probe-mkv "$SOURCE" "$CLIPS_DIR"
else
    python3 "$PY_PKG_DIR/probe.py" probe-bdmv "$SOURCE" "$CLIPS_DIR"
fi

# Build combined inventory
python3 "$PY_PKG_DIR/probe.py" inventory "$WORK_DIR" "$CLIPS_DIR" > "$INVENTORY_FILE"

log "Inventory complete: $(python3 "$PY_PKG_DIR/probe.py" summary "$INVENTORY_FILE")"

# ─── Phase 2: Classify ───────────────────────────────────────────────────────

log "Phase 2: Classifying content..."

CLASSIFY_FILE="$WORK_DIR/classify.json"
python3 "$PY_PKG_DIR/classify.py" classify "$INVENTORY_FILE" "$PY_KEEP_ONE" > "$CLASSIFY_FILE"

script_output=$(python3 "$PY_PKG_DIR/classify.py" summary "$CLASSIFY_FILE") || die "Failed to parse classify data"

mapfile -t lines <<< "$script_output"

main_line="${lines[0]:-}"
extras_line="${lines[1]:-}"
menu_line="${lines[2]:-}"
orphan_count="${lines[3]:-0}"
dur_lines=("${lines[@]:4}")

IFS=' ' read -ra MAIN_PLAYLISTS <<< "$main_line"
IFS=' ' read -ra EXTRAS_PLAYLISTS <<< "$extras_line"
IFS=' ' read -ra MENU_PLAYLISTS <<< "$menu_line"

log "Main movie: ${#MAIN_PLAYLISTS[@]} playlist(s)"
idx=0
for pl in "${MAIN_PLAYLISTS[@]}"; do
    dur="${dur_lines[$idx]:-?}"
    info "$pl — $dur"
    ((idx++)) || true
done
log "Extras: ${#EXTRAS_PLAYLISTS[@]} playlist(s)"
log "Menus: ${#MENU_PLAYLISTS[@]} playlist(s) + ${orphan_count} orphan clips"

# Verify a main movie was identified
[[ ${#MAIN_PLAYLISTS[@]} -gt 0 ]] || die "No main movie playlist identified. Check the source disc structure."

# ─── Phase 3: Budget ─────────────────────────────────────────────────────────

log "Phase 3: Calculating space budget..."

BUDGET_FILE="$WORK_DIR/budget.json"
BUDGET_ARGS=(
    --extras-scale "$EXTRAS_SCALE"
    --extras-crf "$EXTRAS_CRF"
    --safety-margin "$SAFETY_MARGIN"
    --extras-ab "$EXTRAS_AUDIO_BITRATE"
    --main-audio "$MAIN_AUDIO_BITRATE"
    --commentary-ab "$COMMENTARY_AUDIO_BITRATE"
)
if [[ -n "$TARGET_GIB" ]]; then
    BUDGET_ARGS+=(--target-gib "$TARGET_GIB")
else
    BUDGET_ARGS+=(--target-mib 23500)
fi
if [[ -n "$OVERHEAD_MB" ]]; then
    BUDGET_ARGS+=(--overhead-mb "$OVERHEAD_MB")
fi
if [[ -n "$FIXED_BITRATE" ]]; then
    BUDGET_ARGS+=(--fixed-bitrate "$FIXED_BITRATE")
fi
if [[ -n "$FIXED_CRF" ]]; then
    BUDGET_ARGS+=(--fixed-crf "$FIXED_CRF")
fi
$REENC_AUDIO && BUDGET_ARGS+=(--reencode-audio)
$MOVIE_ONLY && BUDGET_ARGS+=(--movie-only)
$NO_EXTRAS && BUDGET_ARGS+=(--no-extras)
python3 "$PY_PKG_DIR/budget.py" budget "$INVENTORY_FILE" "$CLASSIFY_FILE" "${BUDGET_ARGS[@]}" > "$BUDGET_FILE"

log "Budget summary:"
python3 "$PY_PKG_DIR/budget.py" summary "$BUDGET_FILE" 2>/dev/null

if $DRY_RUN; then
    log "Dry run complete. Summary above."
    log "Work dir: $WORK_DIR"
    exit 0
fi

# ─── Phase 4: Encode ─────────────────────────────────────────────────────────

log "Phase 4: Encoding..."

ENCODE_DIR="$WORK_DIR/encode"
mkdir -p "$ENCODE_DIR"

# Pre-compute ALL data for Phase 4 + Phase 5 in a single systemd-run call

pre_nice_prop=()
if [[ "${NICE:-0}" -gt 0 ]]; then
    pre_nice_prop=(--property=Nice="$NICE")
fi
systemd-run --user --wait -q -u "bd_pre.${RANDOM}.$$" "${pre_nice_prop[@]}" -- python3 "$PY_PKG_DIR/precompute.py" "$INVENTORY_FILE" "$BUDGET_FILE" "$CLASSIFY_FILE" "$WORK_DIR" "$CLIPS_DIR"

# Read budget values (builtins only)
{
    read MAIN_BITRATE || true
    read MAIN_MAXRATE || true
    read MAIN_BUFSIZE || true
} < "$WORK_DIR/.budget_values.txt"
[[ -z "$MAIN_BITRATE" ]] && MAIN_BITRATE=20000000
[[ -z "$MAIN_MAXRATE" ]] && MAIN_MAXRATE=22000000
[[ -z "$MAIN_BUFSIZE" ]] && MAIN_BUFSIZE=30000000

# Read clip lists (builtins only, use read loop for line-separated lists)
EXTRAS_CLIPS=""
while read -r cid; do
    EXTRAS_CLIPS+="$cid"$'\n'
done < "$WORK_DIR/.extras_clips.txt"

MAIN_CLIPS=""
while read -r cid; do
    MAIN_CLIPS+="$cid"$'\n'
done < "$WORK_DIR/.main_clips.txt"

# Read FPS for all clips + all-clip-ID list (builtins only)
declare -A CLIP_FPS
while IFS='|' read -r cid fps; do
    CLIP_FPS[$cid]="$fps"
done < "$WORK_DIR/.clip_fps.txt"

ALL_CLIP_IDS=""
while read -r cid; do
    ALL_CLIP_IDS+="$cid"$'\n'
done < "$WORK_DIR/.all_clips.txt"

# Trim trailing newlines from clip lists (consistent for reuse)
EXTRAS_CLIPS="${EXTRAS_CLIPS%$'\n'}"
MAIN_CLIPS="${MAIN_CLIPS%$'\n'}"
ALL_CLIP_IDS="${ALL_CLIP_IDS%$'\n'}"

# Common x264 BD-compat opts
BD_X264_OPTS="bluray-compat=1"

# Encode extras (single-pass CRF, downscale to 720p)
if [[ -n "$EXTRAS_CLIPS" ]] && ! $NO_EXTRAS && ! $MOVIE_ONLY; then
    log "Encoding extras..."
fi

# Main video bitrate is finalized in encode.py after extras/audio/subtitles are measured.
if [[ -n "$MAIN_CLIPS" ]]; then
    # Trim trailing newline from clip list
    MAIN_CLIPS="${MAIN_CLIPS%$'\n'}"
    log "Encoding extras/audio/subtitles, then main video..."
fi

# Run ALL encoding in a single Python process.
python3 -u "$PY_PKG_DIR/encode.py" "$SOURCE" "$MKV_INPUT" "$ENCODE_DIR" "$WORK_DIR" "$CLIPS_DIR" "$INVENTORY_FILE" "$BD_X264_OPTS" "$MAIN_PRESET" "$MAIN_BITRATE" "$MAIN_MAXRATE" "$MAIN_BUFSIZE" "$MAIN_AUDIO_BITRATE" "$COMMENTARY_AUDIO_BITRATE" "$EXTRAS_AUDIO_BITRATE" "$EXTRAS_CRF" "$EXTRAS_SCALE" "$EXTRAS_CLIPS" "$MAIN_CLIPS" "$NO_EXTRAS" "$MOVIE_ONLY" "$CODEC" "$NICE" "$MAIN_PASSES"
log "  Encoding complete."

# ─── Phase 5: Rebuild ────────────────────────────────────────────────────────

log "Phase 5: Rebuilding BD structure..."

# ── Audio passthrough helpers ──────────────────────────────────────────────
# Count audio tracks for a clip (handles multiple codec extensions)
count_audio() {
    local clip=$1 count=0
    while true; do
        local found=false
        for ext in ac3 eac3 dts thd wav; do
            [[ -f "$ENCODE_DIR/${clip}_audio_${count}.${ext}" ]] && found=true && break
        done
        $found || break
        ((++count))
    done
    echo $count
}

# Find audio file for clip + index; returns 0=found, 1=missing
find_audio() {
    local clip=$1 idx=$2
    for ext in ac3 eac3 dts thd wav; do
        local candidate="$ENCODE_DIR/${clip}_audio_${idx}.${ext}"
        [[ -f "$candidate" ]] && { echo "$candidate"; return 0; }
    done
    return 1
}

# Map file extension to tsMuxeR audio track type
audio_tsmuxer_type() {
    case "${1##*.}" in
        ac3) echo "A_AC3" ;;
        eac3) echo "A_EAC3" ;;
        dts) echo "A_DTS" ;;
        thd) echo "A_TRUEHD" ;;
        wav) echo "A_LPCM" ;;
        *)   echo "A_AC3" ;;
    esac
}

DST="$OUTPUT"

if $MOVIE_ONLY; then
    # ────────────────────────────────────────────────────────────────────
    # Movie-only mode: fresh BD authoring with tsMuxeR (no menus, no extras)
    # ────────────────────────────────────────────────────────────────────
    log "  Movie-only mode: authoring fresh BD..."

    # Read pre-computed Phase 5 data (builtins only, no child processes)
    read main_pl < "$WORK_DIR/.main_playlist.txt"
    read fps < "$WORK_DIR/.main_fps.txt"
    read -r main_chapters < "$WORK_DIR/.main_chapters.txt"
    main_chapters="${main_chapters%$'\n'}"

    META_DIR="$WORK_DIR/meta"
    mkdir -p "$META_DIR"
    META_FILE="$META_DIR/movie.meta"

    # Write MUXOPT header with chapters (use exec to avoid subshell)
    {
        echo "MUXOPT --no-pcr-on-video-pid --new-audio-pes --vbr --blu-ray --custom-chapters=${main_chapters}"
    } > "$META_FILE"

      # Count max audio/subtitle tracks across all clips (builtins only)
      max_audio=0
      max_subs=0
      for clip in $MAIN_CLIPS; do
          a=$(count_audio "$clip"); ((a > max_audio)) && max_audio=$a
          s=0
          while [[ -f "$ENCODE_DIR/${clip}_sub_${s}.sup" || -f "$ENCODE_DIR/${clip}_sub_${s}.srt" ]]; do ((++s)); done
          ((s > max_subs)) && max_subs=$s
      done
      
      # Warn if clips have differing track counts (seamless branching edge case)
      clip_count=0
      for clip in $MAIN_CLIPS; do ((++clip_count)); done
      if [[ $clip_count -gt 1 ]]; then
          audio_mismatch=false sub_mismatch=false
          for clip in $MAIN_CLIPS; do
              a=$(count_audio "$clip"); [[ $a -ne $max_audio ]] && audio_mismatch=true
              s=0; while [[ -f "$ENCODE_DIR/${clip}_sub_${s}.sup" || -f "$ENCODE_DIR/${clip}_sub_${s}.srt" ]]; do ((++s)); done
              [[ $s -ne $max_subs ]] && sub_mismatch=true
          done
         if $audio_mismatch || $sub_mismatch; then
             warn "Multi-clip title with track count mismatches detected (seamless branching)"
             warn "  Some clips may have gaps in audio/subtitle tracks — test playback carefully"
         fi
     fi

    # Write video tracks
    first=true
    for clip in $MAIN_CLIPS; do
        vf="$ENCODE_DIR/${clip}_video.$VIDEO_EXT"
        [[ -f "$vf" && -s "$vf" ]] || { warn "Missing/empty video for clip ${clip}"; continue; }
        if $first; then
            echo "$MUX_VIDEO_TYPE, \"$vf\"${TRACK_ARG}, fps=$fps, insertSEI, contSPS" >> "$META_FILE"
        else
            echo "+$MUX_VIDEO_TYPE, \"$vf\"${TRACK_ARG}, fps=$fps, insertSEI, contSPS" >> "$META_FILE"
        fi
        first=false
    done
    if $first; then
        die "No valid video tracks found for any main clip — check encoding output in $ENCODE_DIR"
    fi

    # Write audio tracks (grouped by track index across clips)
    for ((aidx = 0; aidx < max_audio; aidx++)); do
        first=true
        for clip in $MAIN_CLIPS; do
            af=$(find_audio "$clip" "$aidx") || continue
            atype=$(audio_tsmuxer_type "$af")
            if $first; then
                echo "${atype}, \"$af\"" >> "$META_FILE"
            else
                echo "+${atype}, \"$af\"" >> "$META_FILE"
            fi
            first=false
        done
    done

    # Write subtitle tracks (grouped by track index across clips)
    srt_skipped=false
    for ((sidx = 0; sidx < max_subs; sidx++)); do
        first=true
        for clip in $MAIN_CLIPS; do
            sf_sup="$ENCODE_DIR/${clip}_sub_${sidx}.sup"
            sf_srt="$ENCODE_DIR/${clip}_sub_${sidx}.srt"
            if [[ -f "$sf_sup" ]]; then
                sf="$sf_sup"; scodec="S_HDMV/PGS"
            elif [[ -f "$sf_srt" ]]; then
                # SRT subtitles are currently skipped by this script; PGS is passed through.
                srt_skipped=true
                continue
            else
                continue
            fi
            if $first; then
                echo "${scodec}, \"$sf\"" >> "$META_FILE"
            else
                echo "+${scodec}, \"$sf\"" >> "$META_FILE"
            fi
            first=false
        done
    done
    if $srt_skipped; then
        warn "SRT subtitles skipped — tsMuxeR font rendering unsupported. Use PGS subs instead."
    fi

    # Dump meta file for debugging
    log "  tsMuxeR meta file:"
    while read -r meta_line; do log "    $meta_line"; done < "$META_FILE"

    log "  Running tsMuxeR..."
    run_ff "$TSMUXER_BIN" "$META_FILE" "$DST" > "$WORK_DIR/.tsmuxer_out.txt" 2>&1 || {
        while IFS= read -r tline; do log "    tsMuxeR: $tline"; done < "$WORK_DIR/.tsmuxer_out.txt"
        die "tsMuxeR authoring failed"
    }
    while IFS= read -r tline; do log "    tsMuxeR: $tline"; done < "$WORK_DIR/.tsmuxer_out.txt"
    log "  BDMV folder created: $DST"

    log "  Fresh BD structure complete"
else
    # ────────────────────────────────────────────────────────────────────
    # Surgical replacement mode: preserve original menus, files, structure
    # ────────────────────────────────────────────────────────────────────

    REBUILD_DIR="$WORK_DIR/rebuild"
    mkdir -p "$REBUILD_DIR"

    # Build fresh BD structure (don't rm -rf "$DST" — that deletes run.log!)
    mkdir -p "$DST/BDMV/PLAYLIST" "$DST/BDMV/CLIPINF" "$DST/BDMV/STREAM"
    mkdir -p "$DST/BDMV/BACKUP/PLAYLIST" "$DST/BDMV/BACKUP/CLIPINF"
    mkdir -p "$DST/CERTIFICATE"

     # Copy source BD metadata
     run_ff cp "$SOURCE/index.bdmv" "$DST/BDMV/"
     if [[ -f "$SOURCE/MovieObject.bdmv" ]]; then run_ff cp "$SOURCE/MovieObject.bdmv" "$DST/BDMV/"; fi
    [[ -d "$SOURCE/../CERTIFICATE" ]] && run_ff cp -r "$SOURCE/../CERTIFICATE/"* "$DST/CERTIFICATE/" 2>/dev/null || true
    [[ -d "$SOURCE/CERTIFICATE" ]] && run_ff cp -r "$SOURCE/CERTIFICATE/"* "$DST/CERTIFICATE/" 2>/dev/null || true

    # Discover which clips were re-encoded (builtins only)
    ENCODED_CLIP_IDS=""
    encode_dir="$WORK_DIR/encode"
    for f in "$encode_dir/"*_video.$VIDEO_EXT; do
        [[ -f "$f" ]] || continue
        fname="${f##*/}"
        cid="${fname%_video.$VIDEO_EXT}"
        ENCODED_CLIP_IDS+="$cid "
    done

    encoded_count=0
    log "Re-encoded clips:"
    for cid in $ENCODED_CLIP_IDS; do
        [[ -n "$cid" ]] || continue
        [[ -f "$encode_dir/${cid}_video.$VIDEO_EXT" ]] || continue
        [[ -f "$DST/BDMV/STREAM/${cid}.m2ts" ]] && continue
        ((++encoded_count))
        fps=${CLIP_FPS[$cid]:-23.976}

        # Count audio / subtitle tracks in encoded output
        a=$(count_audio "$cid")
        s=0; while [[ -f "$encode_dir/${cid}_sub_${s}.sup" ]]; do ((++s)); done

        # Build tsMuxeR meta file (builtins only)
        meta="$REBUILD_DIR/${cid}.meta"
        tmpout="$REBUILD_DIR/${cid}_output"
        {
            echo "MUXOPT --no-pcr-on-video-pid --new-audio-pes --vbr --blu-ray"
            echo "$MUX_VIDEO_TYPE, \"$encode_dir/${cid}_video.$VIDEO_EXT\"${TRACK_ARG}, fps=$fps, insertSEI, contSPS"
            aidx=0
            while true; do
                af=$(find_audio "$cid" "$aidx") || break
                atype=$(audio_tsmuxer_type "$af")
                echo "${atype}, \"$af\""
                ((++aidx))
            done
            sidx=0
            while [[ -f "$encode_dir/${cid}_sub_${sidx}.sup" ]]; do
                echo "S_HDMV/PGS, \"$encode_dir/${cid}_sub_${sidx}.sup\""
                ((++sidx))
            done
        } > "$meta"

        log "  Remuxing: ${cid}.m2ts ($a audio, $s subtitle)"
        mkdir -p "$tmpout" 2>/dev/null || true
        run_ff "$TSMUXER_BIN" "$meta" "$tmpout" || {
            warn "tsMuxeR failed for clip ${cid}"
            continue
        }

         # Copy remuxed output to destination
         new_m2ts=("$tmpout/BDMV/STREAM/"*.m2ts)
         new_clpi=("$tmpout/BDMV/CLIPINF/"*.clpi)
         if [[ -n "${new_m2ts[0]:-}" ]] && [[ -n "${new_clpi[0]:-}" ]]; then
             # Warn if tsMuxeR split the clip into multiple parts (unsupported in surgical mode)
             if [[ ${#new_m2ts[@]} -gt 1 ]]; then
                 warn "  tsMuxeR split clip ${cid} into ${#new_m2ts[@]} parts (only using first)"
                 warn "  For multi-part remuxing, use --movie-only mode instead"
             fi
             run_ff cp "$new_m2ts" "$DST/BDMV/STREAM/${cid}.m2ts" || true
             run_ff cp "$new_clpi" "$DST/BDMV/CLIPINF/${cid}.clpi" || true
             log "    done: ${cid}.m2ts"
         else
             warn "tsMuxeR produced no output for ${cid}"
         fi
    done

    # Build map of extra clip IDs for --no-extras filtering
    declare -A EXTRA_CLIP_MAP
    if $NO_EXTRAS; then
        for cid in $EXTRAS_CLIPS; do
            [[ -n "$cid" ]] && EXTRA_CLIP_MAP["$cid"]=1
        done
    fi

    # Copy un-encoded clips verbatim (builtins only)
    log "Copying un-encoded clips..."
    for cid in $ALL_CLIP_IDS; do
        [[ -n "$cid" ]] || continue
        [[ -f "$DST/BDMV/STREAM/${cid}.m2ts" ]] && continue
        # Skip extras when --no-extras is set
        if $NO_EXTRAS && [[ -n "${EXTRA_CLIP_MAP[$cid]:-}" ]]; then
            continue
        fi
        # Check if this clip was encoded (remux already placed it)
        was_encoded=false
        for ecid in $ENCODED_CLIP_IDS; do
            [[ "$ecid" == "$cid" ]] && was_encoded=true && break
        done
        if $was_encoded; then
            # Fallback: copy original
            [[ -f "$DST/BDMV/STREAM/${cid}.m2ts" ]] && continue
            warn "  Falling back to original for ${cid}.m2ts"
        fi
        run_ff cp "$SOURCE/STREAM/${cid}.m2ts" "$DST/BDMV/STREAM/${cid}.m2ts" || true
        run_ff cp "$SOURCE/CLIPINF/${cid}.clpi" "$DST/BDMV/CLIPINF/${cid}.clpi" || true
    done

    # Copy orphan clips — clips in source STREAM/CLIPINF not referenced by any
    # playlist but still part of the BD structure (e.g. FirstPlayback assets
    # referenced directly by MovieObjects or BD-J objects)
    for m2ts in "$SOURCE/STREAM/"*.m2ts; do
        [[ -f "$m2ts" ]] || continue
        fname="${m2ts##*/}"
        cid="${fname%.m2ts}"
        [[ -f "$DST/BDMV/STREAM/${cid}.m2ts" ]] && continue
        log "  Copying orphan clip: ${cid}.m2ts"
        run_ff cp "$m2ts" "$DST/BDMV/STREAM/${cid}.m2ts" || true
        [[ -f "$SOURCE/CLIPINF/${cid}.clpi" ]] && run_ff cp "$SOURCE/CLIPINF/${cid}.clpi" "$DST/BDMV/CLIPINF/${cid}.clpi" || true
    done

    # Copy all MPLS files
    run_ff cp "$SOURCE/PLAYLIST/"*.mpls "$DST/BDMV/PLAYLIST/" 2>/dev/null || true

    # Copy extra metadata directories
    for dir in AUXDATA META BDJO JAR; do
        [[ -d "$SOURCE/$dir" ]] && run_ff cp -r "$SOURCE/$dir" "$DST/BDMV/" 2>/dev/null || true
    done

     # Copy BACKUP
     run_ff cp "$SOURCE/index.bdmv" "$DST/BDMV/BACKUP/" || true
     if [[ -f "$SOURCE/MovieObject.bdmv" ]]; then run_ff cp "$SOURCE/MovieObject.bdmv" "$DST/BDMV/BACKUP/"; fi
    run_ff cp "$SOURCE/BACKUP/PLAYLIST/"*.mpls "$DST/BDMV/BACKUP/PLAYLIST/" 2>/dev/null || true
    run_ff cp "$DST/BDMV/CLIPINF/"*.clpi "$DST/BDMV/BACKUP/CLIPINF/" 2>/dev/null || true

fi  # end if MOVIE_ONLY

# Compute ISO/disc volume label from source title (ISO9660 rules: uppercase, no spaces)
ISO_LABEL=$(get_source_title "$SOURCE")
ISO_LABEL="${ISO_LABEL^^}"
ISO_LABEL="${ISO_LABEL// /_}"
ISO_LABEL="${ISO_LABEL//[^A-Za-z0-9_]/}"
ISO_LABEL="${ISO_LABEL:0:32}"
[[ -z "$ISO_LABEL" ]] && ISO_LABEL="BD_SHRINK"

# Ensure CERTIFICATE exists before ISO/burn phases (tsMuxeR creates it with --blu-ray,
# but this guarantees it for all paths including edge cases)
mkdir -p "$DST/CERTIFICATE"

# Create ISO if explicitly requested (--iso)
if $OUTPUT_ISO; then
    if [[ "$OUTPUT" == *.iso ]]; then
        ISO_OUT="$OUTPUT"
    else
        iso_title=$(get_source_title "$SOURCE")
        ISO_OUT="${OUTPUT%/}/${iso_title}.iso"
    fi
    log "Creating ISO: ${ISO_OUT}..."

    # Only include BDMV and CERTIFICATE; never include the .work directory.
    # Prefer tsMuxeR's UDF 2.50 writer, then UDF-capable genisoimage/mkisofs.
    # Write to a temporary sibling and move into place only after UDF validation,
    # so a failed run cannot leave (or overwrite with) an unplayable ISO.
    ISO_TMP="${ISO_OUT%.iso}.partial.$$.iso"
    tsmuxer_help="$("$TSMUXER_BIN" --help 2>&1 || true)"
    if [[ "$tsmuxer_help" == *"--bdmv-to-iso"* ]]; then
        log "  Using tsMuxeR to create a UDF 2.50 Blu-ray image..."
        run_ff "$TSMUXER_BIN" --bdmv-to-iso "$DST/BDMV" "$ISO_TMP" || \
            iso_fail "ISO creation failed with tsMuxeR"
    elif command -v genisoimage &>/dev/null; then
        run_ff genisoimage -udf -allow-limited-size -V "$ISO_LABEL" -o "$ISO_TMP" \
            -graft-points BDMV="$DST/BDMV" CERTIFICATE="$DST/CERTIFICATE" 2>/dev/null || \
            iso_fail "ISO creation failed with genisoimage"
    elif command -v mkisofs &>/dev/null; then
        if LC_ALL=C mkisofs --version 2>&1 | grep -qi xorriso; then
            iso_fail "xorriso's mkisofs shim cannot create the required Blu-ray UDF image. Use tsMuxeR 4+ or install genisoimage."
        else
            run_ff mkisofs -udf -allow-limited-size -V "$ISO_LABEL" -o "$ISO_TMP" \
                -graft-points BDMV="$DST/BDMV" CERTIFICATE="$DST/CERTIFICATE" 2>/dev/null || \
                iso_fail "ISO creation failed with mkisofs"
        fi
    else
        iso_fail "No Blu-ray UDF ISO writer found. Use tsMuxeR 4+ or install genisoimage."
    fi

    if [[ ! -f "$ISO_TMP" ]]; then
        iso_fail "ISO creation failed"
    fi
    iso_type="$(LC_ALL=C file -b "$ISO_TMP")"
    [[ "$iso_type" == *UDF* ]] || iso_fail "Created ISO has no UDF filesystem and is not Blu-ray compatible."
    mv -f -- "$ISO_TMP" "$ISO_OUT" || iso_fail "Failed to move verified ISO into place"
    ISO_TMP=""
    log "  ISO verified as UDF: ${ISO_OUT}"
fi

# ─── Phase 6: Validate ───────────────────────────────────────────────────────

log "Phase 6: Validating output..."

# Check output exists
[[ ! -e "$DST" ]] && die "Output does not exist: $DST"

if [[ -d "$DST" ]] && [[ -d "$DST/BDMV" ]]; then
    log "Verifying BDMV structure..."

    # Count and verify files (builtins only)
    m2ts_count=0
    missing_clpi=0
    for m2ts in "$DST/BDMV/STREAM/"*.m2ts; do
        [[ -f "$m2ts" ]] || continue
        ((++m2ts_count))
        fname="${m2ts##*/}"
        cid="${fname%.m2ts}"
        if [[ ! -f "$DST/BDMV/CLIPINF/${cid}.clpi" ]]; then
            warn "Missing CLPI for ${cid}.m2ts"
            ((++missing_clpi))
        fi
    done

    if [[ $m2ts_count -eq 0 ]]; then
        warn "No M2TS files found in STREAM/"
    else
        log "STREAM: $m2ts_count file(s) — ${missing_clpi} missing CLPI"
    fi
fi

# Final output size report vs target/estimated size
if $OUTPUT_ISO && [[ -f "$ISO_OUT" ]]; then
    output_bytes=$(du -sb "$ISO_OUT" | cut -f1)
    python3 "$PY_PKG_DIR/budget.py" report "$BUDGET_FILE" "$output_bytes"
elif [[ -e "$DST" ]]; then
    output_bytes=$(du -sb "$DST" | cut -f1)
    python3 "$PY_PKG_DIR/budget.py" report "$BUDGET_FILE" "$output_bytes"
fi

# ─── Burn ──────────────────────────────────────────────────────────────────────
if $BURN; then
    burn_output
fi

# ─── Done ─────────────────────────────────────────────────────────────────────
log "Done! Output: $DST"
if $HAS_BDJ && ! $MOVIE_ONLY; then
    warn "BD-J disc — test in a software player (VLC/mpv) before burning."
elif $MOVIE_ONLY; then
    info "Movie-only — no BD-J concerns."
fi

# Cleanup
if $CLEAN_WORK; then
    rm -rf "$WORK_DIR" 2>/dev/null || true
    log "Working directory removed: $WORK_DIR"
else
    [[ -n "${REBUILD_DIR:-}" ]] && rm -rf "$REBUILD_DIR" 2>/dev/null || true
    log "Working files retained at: $WORK_DIR (delete manually when satisfied)"
fi

# Clean up ISO mount/extract if applicable
cleanup_iso

if ! $BURN; then
    log "IMPORTANT: Test the output in VLC or mpv before burning to disc!"
fi
