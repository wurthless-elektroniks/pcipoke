#!/bin/sh
# Build the agent's parser self-test (freestanding i386, runs on any x86 Linux).
set -e
cd "$(dirname "$0")"
CC=${CC:-gcc}
$CC -m32 -march=i686 -Os -std=gnu11 -Wall -Wextra -Wno-unused-parameter -Wno-unused-function \
    -ffreestanding -fno-builtin -fno-stack-protector -fno-pic -fno-pie \
    -fno-asynchronous-unwind-tables -fno-tree-loop-distribute-patterns \
    -nostdlib -static -no-pie selftest.c -o selftest
