#!/bin/sh
# Build the pcipoke agent: a static, freestanding Linux binary for one platform.
# Needs only a C compiler that can target the platform's CPU; no libc for it.
#   ./build.sh                    -> pcipoke-agent for the i86pc platform
#   PLATFORM=fake ./build.sh      -> pcipoke-agent-fake, for testing the client
#                                    without hardware (needs an i386-capable
#                                    Linux to run, for now)
#   CC=clang ./build.sh           (clang uses ld.lld)
set -e
cd "$(dirname "$0")"
CC=${CC:-gcc}
PLATFORM=${PLATFORM:-i86pc}
OUT=pcipoke-agent
case "$PLATFORM" in
  i86pc) ARCH=i386 ;;
  fake)  ARCH=i386; OUT=pcipoke-agent-fake ;;
  *) echo "build.sh: unknown PLATFORM $PLATFORM (known: i86pc, fake)" >&2; exit 1 ;;
esac
case "$ARCH" in
  i386) ARCH_CFLAGS="-m32 -march=i686"; CLANG_TARGET=i386-linux-gnu ;;
esac
PLATFORM_DEFINE=PLATFORM_$(echo "$PLATFORM" | tr a-z A-Z)
CFLAGS="$ARCH_CFLAGS -Os -std=gnu11 -Wall -Wextra -Wno-unused-parameter
        -ffreestanding -fno-builtin -fno-stack-protector -fno-pic -fno-pie
        -fno-asynchronous-unwind-tables -fno-tree-loop-distribute-patterns
        -ffunction-sections -fdata-sections -D$PLATFORM_DEFINE"
LDFLAGS="-nostdlib -static -no-pie -Wl,--gc-sections -Wl,--build-id=none"
case "$CC" in
  *clang*) CFLAGS="--target=$CLANG_TARGET $CFLAGS"; LDFLAGS="$LDFLAGS -fuse-ld=lld" ;;
esac
SRCS="agent.c util.c pcidev.c devmem.c arch_$ARCH.c platform_$PLATFORM.c"
$CC $CFLAGS $LDFLAGS $SRCS -o $OUT
strip $OUT 2>/dev/null || true
ls -l $OUT
