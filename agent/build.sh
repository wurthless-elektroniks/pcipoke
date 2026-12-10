#!/bin/sh
# Build the pcipoke agent: a static, freestanding i386 Linux binary.
# Needs only a gcc (or clang) that can target 32-bit x86; no 32-bit libc.
#   ./build.sh            -> pcipoke-agent
#   CC=clang ./build.sh   (clang uses ld.lld)
set -e
cd "$(dirname "$0")"
CC=${CC:-gcc}
CFLAGS="-m32 -march=i686 -Os -std=gnu11 -Wall -Wextra -Wno-unused-parameter
        -ffreestanding -fno-builtin -fno-stack-protector -fno-pic -fno-pie
        -fno-asynchronous-unwind-tables -fno-tree-loop-distribute-patterns
        -ffunction-sections -fdata-sections"
LDFLAGS="-nostdlib -static -no-pie -Wl,--gc-sections -Wl,--build-id=none"
case "$CC" in
  *clang*) CFLAGS="--target=i386-linux-gnu $CFLAGS"; LDFLAGS="$LDFLAGS -fuse-ld=lld" ;;
esac
$CC $CFLAGS $LDFLAGS agent.c -o pcipoke-agent
strip pcipoke-agent 2>/dev/null || true
ls -l pcipoke-agent
