#!/bin/sh
# Builds 86Box's mach64 draw engine harness into build/.
#   BOX=path/to/86Box ./build.sh [NAME]        (default: the 86Box checkout next to pcipoke, build/harness)
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
BOX=${BOX:-$HERE/../../../86Box}
mkdir -p "$HERE/build"
${CC:-cc} -O2 -w -I"$BOX/src/include" -I"$BOX/src/cpu" -I"$BOX/src" -o "$HERE/build/${1:-harness}" "$HERE/harness.c" \
	"$BOX/src/video/vid_ati_mach64_accel.c" "$BOX/src/video/vid_ati_mach64_3d.c" "$BOX/src/video/vid_ati_mach64_idct.c" -lm -lpthread
echo "built $HERE/build/${1:-harness}"
