#!/bin/sh
# Builds the MAME RAGE II renderer harness and the reference renderer into build/.
#   MAME=path/to/mame ./build.sh        (default: the mame checkout next to pcipoke)
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
MAME=${MAME:-$HERE/../../../mame}
VIDEO=$MAME/src/devices/video
mkdir -p "$HERE/build"
CXX=${CXX:-c++}
$CXX -std=c++20 -O2 -I"$HERE/mock" -I"$VIDEO" -o "$HERE/build/harness" "$HERE/harness.cpp" "$VIDEO/atirage_render.cpp"
$CXX -std=c++20 -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=undefined -I"$HERE/mock" -I"$VIDEO" \
	-o "$HERE/build/harness_san" "$HERE/harness.cpp" "$VIDEO/atirage_render.cpp" || echo "no sanitizer build"
${CC:-cc} -O2 -o "$HERE/build/ref" "$HERE/../rage2_render.c"
echo "built in $HERE/build"
