#!/usr/bin/env python3
"""Pull the Rage 128 CCE microcode out of a driver you have.

    tools/r128_ucode.py FILE                  list the images in FILE
    tools/r128_ucode.py FILE -o OUT [-n N]    write image N (default 0) to OUT

device-tests/rage128_cce_pio.py loads device-tests/data/rage128_cce.bin, which
isn't in the repository because the microcode is ATI's:

    tools/r128_ucode.py /path/to/ATIRage128 -o device-tests/data/rage128_cce.bin

FILE is an unpacked driver binary (expand .sy_ files and cabinets first), or C
source with the table in decimal, such as Linux's r128_cce.c (2.6.28). Seen so far:

  - Mac OS X 10.4: ATIRage128.kext/Contents/MacOS/ATIRage128 (Mac OS 9 uploads
    the same image)
  - Windows XP 6.13.3279: ati2dvaa.dll (two images, the same program with its
    constants in different places)
  - Linux: drivers/gpu/drm/r128/r128_cce.c

An image is 256 words of two dwords: PM4_MICROCODE_DATAH (5 bits used) and
PM4_MICROCODE_DATAL. OUT holds DATAH then DATAL for each word, little-endian,
2,048 bytes. Images are found by their first four words, in either byte order
and with either dword first: 0:10803800, 0:10003800, then two words 2:000000xx.
"""
import argparse
import hashlib
import re
import struct
import sys

WORDS = 256
KNOWN = {   # SHA-1 of the 2,048-byte form
    "b92fc8086b356589c104842e3e1ac17c8e49505a": "Mac OS 9 and Mac OS X 10.4",
    "09976ee246fead8ece6af33149ffcdb6c9442a6e": "Linux r128 DRM",
    "6c4003facb77996629e2af287cb418edc66cbccb": "Windows XP 6.13.3279, families 1, 2, 3 and 0x15",
    "f6230ae77ed7f637fb8d1f6a107965bdb82737c6": "Windows XP 6.13.3279, other families",
}


def looks_right(words):
    """Whether (DATAH, DATAL) pairs start as every known image does and keep to DATAH's five bits."""
    return (len(words) == WORDS and words[0] == (0, 0x10803800) and words[1] == (0, 0x10003800)
            and all(h == 2 and low < WORDS for h, low in words[2:4]) and all(h < 32 for h, _ in words))


def find(data):
    """[(where, words)] for the images in data (bytes)."""
    out = []
    for endian, name in (("<", "little-endian"), (">", "big-endian")):
        for m in re.finditer(re.escape(struct.pack(endian + "I", 0x10803800)), data):
            for start, high_first in ((m.start(), False), (m.start() - 4, True)):
                if start < 0 or start + 8 * WORDS > len(data):
                    continue
                d = struct.unpack_from(f"{endian}{2 * WORDS}I", data, start)
                words = list(zip(d[::2], d[1::2])) if high_first else list(zip(d[1::2], d[::2]))
                if looks_right(words):
                    out.append((f"offset {start:#x}, {name}, {'high' if high_first else 'low'} dword first", words))
    # C source: a brace-enclosed list of 512 numbers, high dword first
    for m in re.finditer(rb"\{([^{}]*)\}", data):
        numbers = re.findall(rb"\b(0x[0-9a-fA-F]+|\d+)[uUlL]*\b", re.sub(rb"/\*.*?\*/", b"", m.group(1), flags=re.S))
        if len(numbers) == 2 * WORDS:
            d = [int(n, 0) for n in numbers]
            words = list(zip(d[::2], d[1::2]))
            if looks_right(words):
                out.append((f"offset {m.start():#x}, C source", words))
    return out


def pack(words):
    return b"".join(struct.pack("<II", *w) for w in words)


def name(image):
    """What a 2,048-byte image is, by its SHA-1."""
    return KNOWN.get(hashlib.sha1(image).hexdigest(), "not seen before")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("-o", "--out", help="write an image here")
    ap.add_argument("-n", "--number", type=int, default=0, help="which image to write (default 0)")
    args = ap.parse_args()
    with open(args.file, "rb") as f:
        found = find(f.read())
    if not found:
        sys.exit(f"{args.file}: no Rage 128 microcode found")
    for i, (where, words) in enumerate(found):
        image = pack(words)
        print(f"{i}: {where}: SHA-1 {hashlib.sha1(image).hexdigest()} ({name(image)})")
    if args.out:
        if not 0 <= args.number < len(found):
            sys.exit(f"there is no image {args.number}")
        with open(args.out, "wb") as f:
            f.write(pack(found[args.number][1]))
        print(f"wrote image {args.number} to {args.out}")


if __name__ == "__main__":
    main()
