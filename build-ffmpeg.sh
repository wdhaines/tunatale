#!/usr/bin/env bash
# The one ffmpeg TunaTale runs: ffmpeg, libopus and LAME from pinned sources, the same
# versions and flags on the laptop, in the image and in CI (tunatale-xnv9.10).
#
#   ./build-ffmpeg.sh          build it if it is not built yet; print the folder it is in
#   ./build-ffmpeg.sh find     only print the folder; exit 1 when it is not built
#   PATH="$(./build-ffmpeg.sh):$PATH"      how test.sh, start-dev.sh and switch.sh use it
#
# Homebrew moved the laptop's on any upgrade and Debian's was two versions behind, so the
# box and the laptop encoded with different libraries. The built binary names all three
# versions in `ffmpeg -version`, which scripts/compare_instances.py reads.
#
# A build is kept in $TT_FFMPEG_HOME (default ~/.local/share/tunatale/ffmpeg) under a hash
# of THIS FILE, so nothing recompiles until a pin or a flag here changes; every worktree
# shares it. To move a version: change it and its sha256 (compare the hash with a second
# source, e.g. Homebrew's formula), then measure as the PR of this bead did.
#
# Needs a C compiler, make, curl and zlib's headers; nasm too on x86-64. No pkg-config.
set -euo pipefail

FFMPEG_VERSION=9.1
OPUS_VERSION=1.6.1
LAME_VERSION=4.0
SOURCES=(
  "ffmpeg.tar.xz 1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433 https://ffmpeg.org/releases/ffmpeg-$FFMPEG_VERSION.tar.xz"
  "opus.tar.gz 6ffcb593207be92584df15b32466ed64bbec99109f007c82205f0194572411a1 https://ftp.osuosl.org/pub/xiph/releases/opus/opus-$OPUS_VERSION.tar.gz https://downloads.xiph.org/releases/opus/opus-$OPUS_VERSION.tar.gz"
  "lame.tar.gz 3df5124d5ad3a98312ffd7ba6a9b36230e4f8a3e66d3ce0f425e336c32d216eb https://downloads.sourceforge.net/project/lame/lame/$LAME_VERSION/lame-$LAME_VERSION.tar.gz"
)
export CFLAGS="-O2"

say() { echo "==> $*" >&2; }
die() { echo "build-ffmpeg: $*" >&2; exit 1; }
sha() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
home="${TT_FFMPEG_HOME:-$HOME/.local/share/tunatale/ffmpeg}"
key="$(sha "$here/$(basename "${BASH_SOURCE[0]}")" | cut -c1-12)-$(uname -s)-$(uname -m)"
bin="$home/$key/bin"
if [ -x "$bin/ffmpeg" ] && [ -x "$bin/ffprobe" ]; then echo "$bin"; exit 0; fi
[ "${1:-}" != find ] || exit 1

case "$(uname -m)" in x86_64) command -v nasm >/dev/null || die "nasm is needed on x86-64 (apt-get install nasm)" ;; esac
mkdir -p "$home"
work="$(mktemp -d "$home/.build-XXXXXX")"
trap 'rm -rf "$work"' EXIT
jobs="$(getconf _NPROCESSORS_ONLN)"
prefix="$work/prefix"
mkdir -p "$prefix"

fetch() { # $1 file, $2 sha256, then its URLs, tried in turn
  local file="$1" want="$2" url got
  shift 2
  for url in "$@"; do
    curl -fsSL --retry 3 --connect-timeout 15 --max-time 180 -o "$work/$file" "$url" || { say "no answer: $url"; continue; }
    got="$(sha "$work/$file")"
    [ "$got" = "$want" ] || die "$url is not the pinned source: sha256 $got, expected $want"
    mkdir "$work/${file%%.*}"
    tar -xf "$work/$file" -C "$work/${file%%.*}" --strip-components 1
    return 0
  done
  die "could not download $file"
}

step() { # $1 name, then a command: quiet, but its log is printed when it fails
  local name="$1" log
  shift
  log="$work/$name.log"
  say "$name"
  "$@" > "$log" 2>&1 || { tail -40 "$log" >&2; die "$name failed"; }
}

together() { # wait for every background job named; the first failure stops the build
  local pid
  for pid in "$@"; do wait "$pid" || exit 1; done
}

library() { # $1 folder, then configure flags
  local name="$1"
  shift
  cd "$work/$name"
  step "$name-configure" ./configure --prefix="$prefix" --disable-shared --enable-static --disable-dependency-tracking "$@"
  step "$name-make" make -j "$jobs"
  step "$name-install" make install
}

say "building ffmpeg $FFMPEG_VERSION, libopus $OPUS_VERSION, LAME $LAME_VERSION (once; $bin)"
pids=()
for source in "${SOURCES[@]}"; do
  # shellcheck disable=SC2086  # the fields are split on purpose
  fetch $source & pids+=($!)
done
together "${pids[@]}"

# The three ask pkg-config only about each other (ffmpeg about libopus; LAME will not configure
# without one). This answers the same way on every machine, so no machine's own pkg-config,
# and nothing it would find, can be picked up.
cat > "$work/pkg-config" <<PC
#!/bin/sh
case "\$*" in
  *-pkgconfig-version*) exit 0 ;;
  --version) echo 0.29.2 ;;
  *--modversion*opus*) echo $OPUS_VERSION ;;
  *--cflags*opus*) echo "-I$prefix/include/opus" ;;
  *--libs*opus*) echo "-L$prefix/lib -lopus -lm" ;;
  *--exists*opus*) exit 0 ;;
  *) exit 1 ;;
esac
PC
chmod +x "$work/pkg-config"
export PKG_CONFIG="$work/pkg-config"

library opus --disable-doc --disable-extra-programs & opus=$!
library lame --disable-decoder --disable-frontend --disable-gtktest & lame=$!
together "$opus" "$lame"

cd "$work/ffmpeg"
# Every decoder and filter ffmpeg has of its own is kept, so a new call in the app does not
# need a new build. --disable-autodetect keeps out whatever else the machine has installed.
step ffmpeg-configure ./configure --prefix="$prefix" --pkg-config="$work/pkg-config" \
  --disable-autodetect --disable-shared --enable-static --disable-doc --disable-debug --disable-network \
  --disable-ffplay --enable-zlib --enable-libopus --enable-libmp3lame \
  --extra-cflags="-I$prefix/include" --extra-ldflags="-L$prefix/lib" --extra-libs="-lm" \
  --extra-version="tunatale-opus$OPUS_VERSION-lame$LAME_VERSION"
step ffmpeg-make make -j "$jobs"
step ffmpeg-install make install

# Read whole before searching: `| grep -q` closes the pipe at the first match, and under
# pipefail ffmpeg's broken pipe then read as "no such encoder" (Linux, 2026-12-21).
encoders="$("$prefix/bin/ffmpeg" -hide_banner -encoders 2>/dev/null)"
for encoder in libopus libmp3lame; do
  [[ "$encoders" == *" $encoder "* ]] || die "the build has no $encoder encoder"
done
mkdir -p "$home/$key"
rm -rf "$bin"
mkdir "$work/bin"
cp "$prefix/bin/ffmpeg" "$prefix/bin/ffprobe" "$work/bin/"  # the restore drill reads lengths with ffprobe
mv "$work/bin" "$bin"   # a half-finished build is never found
say "built $("$bin/ffmpeg" -version | sed -n 1p)"
echo "$bin"
