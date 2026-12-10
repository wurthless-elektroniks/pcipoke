"""Generic PCI configuration-space helpers for boot hooks and tests.

Nothing here knows about particular cards.
"""
from .rig import parse_bdf

# Type 0/1 header offsets
VENDOR_ID = 0x00
COMMAND = 0x04
STATUS = 0x06
CLASS_REV = 0x08
CACHE_LINE_SIZE = 0x0C
LATENCY_TIMER = 0x0D
HEADER_TYPE = 0x0E
BAR0 = 0x10
ROM_BAR = 0x30                  # type 0 header
SECONDARY_BUS = 0x19            # type 1 (bridge) header
BRIDGE_CONTROL = 0x3E           # type 1 (bridge) header

# COMMAND bits
CMD_IO = 0x0001
CMD_MEMORY = 0x0002
CMD_BUS_MASTER = 0x0004
CMD_PARITY = 0x0040
CMD_SERR = 0x0100

# BRIDGE_CONTROL bits
BCTL_ISA = 0x0004
BCTL_VGA = 0x0008


def command(rig, bdf):
    return rig.cfg_read(bdf, COMMAND, 2)


def set_command_bits(rig, bdf, bits, clear=0):
    """Read-modify-write the COMMAND register. Returns the new value."""
    old = rig.cfg_read(bdf, COMMAND, 2)
    new = (old | bits) & ~clear & 0xFFFF
    if new != old:
        rig.cfg_write(bdf, COMMAND, new, 2)
    return new


def bar_registers(rig, bdf):
    """The six raw BAR register values of a type 0 function (no sizing)."""
    with rig.batch() as b:
        regs = [b.cfg_read(bdf, BAR0 + 4 * i) for i in range(6)]
    return [r.value for r in regs]


def find_upstream_bridge(rig, bdf):
    """The Device of the PCI-to-PCI bridge whose secondary bus holds bdf, or
    None for a device on bus 0."""
    bus = parse_bdf(bdf) >> 8
    if bus == 0:
        return None
    for d in rig.info.devices:
        if d.class_code >> 8 == 0x0604 and rig.cfg_read(d.bdf, SECONDARY_BUS, 1) == bus:
            return d
    return None


def bridge_forwards_vga(rig, bridge):
    """True if the bridge forwards legacy VGA addresses (0xA0000, 0x3B0-0x3DF)
    to its secondary bus."""
    return bool(rig.cfg_read(bridge.bdf, BRIDGE_CONTROL, 2) & BCTL_VGA)
