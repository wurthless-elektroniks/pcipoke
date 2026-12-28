#!/bin/sh
# Builds 86Box's Rage 128 3D and 2D engines into build/.
#   BOX=path/to/86Box ./build.sh [NAME]        (default: the 86Box checkout next to pcipoke, build/harness)
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
BOX=${BOX:-$HERE/../../../86Box}
V="$BOX/src/video/vid_ati_rage128"
mkdir -p "$HERE/build"
case $(uname) in Darwin) GC=-Wl,-dead_strip ;; *) GC=-Wl,--gc-sections ;; esac
${CC:-cc} -std=gnu11 -O2 -w -ffunction-sections -fdata-sections $GC -I"$BOX/src/include" -I"$BOX/src/cpu" -I"$BOX/src/video" -o "$HERE/build/${1:-harness}" \
	"$HERE/harness.c" "$HERE/stubs.c" "${V}_3d.c" "${V}_2d.c" "${V}_mem.c" "${V}_raster.c" "${V}_jit.c" -lm -lpthread
echo "built $HERE/build/${1:-harness}"
