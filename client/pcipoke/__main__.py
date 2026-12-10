"""pcipoke command line: poke the rig by hand.

    pcipoke info
    pcipoke rd ADDR [WIDTH]              pcipoke wr ADDR VALUE [WIDTH]
    pcipoke cfg BDF OFFSET [WIDTH]       pcipoke cfgw BDF OFFSET VALUE [WIDTH]
    pcipoke in PORT [WIDTH]              pcipoke out PORT VALUE [WIDTH]
    pcipoke dump ADDR LENGTH [WIDTH]     pcipoke cfgdump BDF
    pcipoke reboot [MODE] [--no-wait]    pcipoke discover [IFACE_ADDR]

Reboot modes: 1 = port 0xCF9 hard reset (default, also resets the PCI bus),
2 = 0xCF9 full reset, 0 = kernel restart (needs the Force board's power-button
jumper removed).

Numbers accept 0x hex. WIDTH is in bytes (1, 2, 4; default 4 for memory and
config space, 1 for ports). BDF is like 01:00.0. The rig's address comes from
--host, $PCIPOKE_HOST or 10.77.0.2.
"""
import argparse
import os
import sys

from . import AgentError, Rig, RigLost, discover


def num(text):
    return int(text, 0)


def hexdump(data, base):
    for off in range(0, len(data), 16):
        row = data[off:off + 16]
        hexes = " ".join(f"{b:02x}" for b in row)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in row)
        print(f"{base + off:08x}  {hexes:<47}  {text}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pcipoke", description="Poke the pcipoke rig by hand.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--host", help="rig address (default $PCIPOKE_HOST or 10.77.0.2)")
    ap.add_argument("--port", type=int, help="agent TCP port")
    ap.add_argument("command")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--no-wait", action="store_true", help="reboot: don't wait for the rig to come back")
    o = ap.parse_args(argv)
    a = o.args

    def need(n_min, n_max, usage):
        if not n_min <= len(a) <= n_max:
            ap.error(f"usage: pcipoke {o.command} {usage}")

    if o.command == "discover":
        need(0, 1, "[IFACE_ADDR]")
        found = discover(iface_addr=a[0] if a else "0.0.0.0")
        for host, port, boot_id, instance in found:
            print(f"{host}:{port} boot {boot_id} instance {instance}")
        if not found:
            print("no beacons heard (the agent only sends them with -b)")
        return 0

    try:
        with Rig(o.host, o.port) as rig:
            c = o.command
            if c == "info":
                print(rig.info)
                for d in rig.info.devices:
                    for b in d.bars:
                        if b.assigned:
                            print(f"    {d.name} {b!r}")
            elif c == "rd":
                need(1, 2, "ADDR [WIDTH]")
                w = num(a[1]) if len(a) > 1 else 4
                print(f"{rig.read(num(a[0]), w):#0{2 + 2 * w}x}")
            elif c == "wr":
                need(2, 3, "ADDR VALUE [WIDTH]")
                rig.write(num(a[0]), num(a[1]), num(a[2]) if len(a) > 2 else 4)
            elif c == "cfg":
                need(2, 3, "BDF OFFSET [WIDTH]")
                w = num(a[2]) if len(a) > 2 else 4
                print(f"{rig.cfg_read(a[0], num(a[1]), w):#0{2 + 2 * w}x}")
            elif c == "cfgw":
                need(3, 4, "BDF OFFSET VALUE [WIDTH]")
                rig.cfg_write(a[0], num(a[1]), num(a[2]), num(a[3]) if len(a) > 3 else 4)
            elif c == "in":
                need(1, 2, "PORT [WIDTH]")
                w = num(a[1]) if len(a) > 1 else 1
                print(f"{rig.io_read(num(a[0]), w):#0{2 + 2 * w}x}")
            elif c == "out":
                need(2, 3, "PORT VALUE [WIDTH]")
                rig.io_write(num(a[0]), num(a[1]), num(a[2]) if len(a) > 2 else 1)
            elif c == "dump":
                need(2, 3, "ADDR LENGTH [WIDTH]")
                addr = num(a[0])
                hexdump(rig.read_block(addr, num(a[1]), num(a[2]) if len(a) > 2 else 4), addr)
            elif c == "cfgdump":
                need(1, 1, "BDF")
                hexdump(rig.cfg_dump(a[0]), 0)
            elif c == "reboot":
                need(0, 1, "[MODE]")
                info = rig.reboot(num(a[0]) if a else Rig.DEFAULT_REBOOT_MODE, wait=not o.no_wait)
                if info:
                    print(f"back up: instance {info.instance}, boot {info.boot_id}")
            else:
                ap.error(f"unknown command {c!r}")
    except BrokenPipeError:                     # output piped into head etc.
        sys.stdout = open(os.devnull, "w")
        return 0
    except AgentError as e:
        print(f"pcipoke: {e}", file=sys.stderr)
        return 1
    except (RigLost, OSError) as e:
        print(f"pcipoke: can't reach the rig: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
