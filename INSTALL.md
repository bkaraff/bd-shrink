# bd_shrink.sh — Installation & Dependencies

## Quick Check

Run this first — it prints which tools are missing and the exact commands to install them:

```bash
./bd_shrink.sh --install-deps
```

## Running from a Checkout

`bd_shrink.sh` calls Python modules in the `bd_shrink/` directory, which must stay next to the script. Keep the repository layout intact.

If you want to run it from `PATH`, create a symlink to `bd_shrink.sh` (symlinks are resolved to the real script location):

```bash
sudo ln -s "$(realpath bd_shrink.sh)" /usr/local/bin/bd_shrink.sh
```

Copying only `bd_shrink.sh` into another directory is not supported — it will stop with an error about the missing Python package directory.

## Required Tools

| Tool | Where to get it | Check |
|------|----------------|-------|
| `ffmpeg` + `ffprobe` | `sudo dnf install ffmpeg` (from rpmfusion-free) | `ffmpeg -version` |
| `tsMuxeR` | Official Linux x86_64 CLI ZIP from [teaching-droid/tsMuxer releases](https://github.com/teaching-droid/tsMuxer/releases) | `~/.local/bin/tsMuxeR` |
| `bc` | `sudo dnf install bc` | `bc --version` |
| `python3` | Usually pre-installed | `python3 --version` |
| `systemd-run` | Part of `systemd` (always present on Fedora) | `systemd-run --version` |
| `file` | Usually pre-installed (`sudo dnf install file`); required when `--iso` verifies UDF | `file --version` |

## tsMuxeR Setup

```bash
# Example using the stable 4.0.0 x86_64 Linux CLI package; newer stable
# releases are listed on the official GitHub Releases page.
install_dir="$HOME/.local/opt/tsmuxer-4.0.0"
mkdir -p "$install_dir" "$HOME/.local/bin"
cd "$install_dir"
curl -fLO https://github.com/teaching-droid/tsMuxer/releases/download/v4.0.0/tsMuxeR-4.0.0-linux-x64.zip
curl -fLO https://github.com/teaching-droid/tsMuxer/releases/download/v4.0.0/tsMuxeR-4.0.0-linux-x64.zip.sha256
sha256sum -c tsMuxeR-4.0.0-linux-x64.zip.sha256
unzip -o tsMuxeR-4.0.0-linux-x64.zip tsMuxeR
chmod 0755 tsMuxeR
ln -sfn "$install_dir/tsMuxeR" "$HOME/.local/bin/tsMuxeR"
"$HOME/.local/bin/tsMuxeR"
```

The script recognizes `~/.local/bin/tsMuxeR` even when that directory is not
on `PATH`, and invokes the resolved executable path through `systemd-run`.

## ffmpeg Setup (Fedora)

```bash
# rpmfusion-free should already be enabled (check with: dnf repolist)
sudo dnf install ffmpeg
```

## Optional: TUI mode

| Tool | Where to get it | Check |
|------|----------------|-------|
| `gum` | `sudo dnf install gum` (Fedora 42+, EPEL 10) | `gum --version` |

## Optional: BD-R burning (`--burn`)

| Tool | Where to get it | Check |
|------|----------------|-------|
| `growisofs` | `sudo dnf install dvd+rw-tools` | `growisofs --version` |
| `genisoimage` | `sudo dnf install genisoimage` | `genisoimage --version` |
| `eject` | Part of `util-linux` (always pre-installed on Fedora) | `eject --version` |

`--iso` uses tsMuxeR 4+'s `--bdmv-to-iso` to create a UDF 2.50 Blu-ray image, falling back to `genisoimage -udf` (or a non-xorriso `mkisofs`) when tsMuxeR lacks that mode; the fallback produces UDF 2.00. ISO creation fails, removes its temporary image, and leaves the BDMV folder in place if no valid UDF image can be produced.

`growisofs` with `genisoimage` burns directly to BD-R with proper UDF bridge data. This is the preferred method for player compatibility.
`xorriso` is pre-installed on Fedora and used as the `--burn --iso` fallback when `growisofs` is missing, but it cannot create Blu-ray UDF ISO images and is not used for `--iso` creation.

## Optional: ISO Input

| Tool | Where to get it | Check |
|------|----------------|-------|
| `mount` | Part of `util-linux` (usually pre-installed) | `mount --version` |
| `bsdtar` or `7z` | `sudo dnf install bsdtar` / `sudo dnf install 7zip` | `bsdtar --version` / `7z` |

`.iso` inputs are mounted read-only with `mount -o loop,ro` when possible, otherwise extracted with `bsdtar` or `7z`.

## Optional: Playback & Testing

| Tool | Where to get it | Check |
|------|----------------|-------|
| `vlc` | `sudo dnf install vlc` | `vlc --version` |
| `mpv` | `sudo dnf install mpv` | `mpv --version` |
| `libbluray` | `sudo dnf install libbluray` | (dependency, no direct command) |
| `libbluray-utils` | `sudo dnf install libbluray-utils` | `bd_info --help` |

Test before burning: `vlc /path/to/BDMV` or `mpv bd:// --bluray-device=/path/to/output`.

## Verification

Run the dry-run to confirm everything works:

```bash
./bd_shrink.sh -s /path/to/BDMV -o /tmp/test -n -f --movie-only
```

Run the test suite from the repository checkout:

```bash
bash -n bd_shrink.sh
python3 -m unittest discover -s tests -v
```
