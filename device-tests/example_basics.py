"""Example tests: they need no test card, so they run on the bare rig.

They double as a check that the rig, agent and client agree with each other.
Copy this file's shape for real tests; delete it once there are some.
"""
from pcipoke.testing import test


@test(cases=lambda t: [d.name for d in t.info.devices])
def config_matches_info(t, case):
    """For every PCI function: config space read through ports 0xCF8/0xCFC
    agrees with the IDs the agent reported in INFO."""
    dev = t.info.find(bdf=case)[0]
    dword0 = t.rig.cfg_read(dev.bdf, 0x00)
    dword8 = t.rig.cfg_read(dev.bdf, 0x08)
    t.check("vendor", expected=dev.vendor, actual=dword0 & 0xFFFF)
    t.check("device", expected=dev.device, actual=dword0 >> 16)
    t.check("revision", expected=dev.revision, actual=dword8 & 0xFF)
    t.check("class", expected=dev.class_code, actual=dword8 >> 8)


@test(needs_dma=True, cases=range(16), seed=1)
def dma_region_readback(t, case):
    """Random blocks written to the reserved RAM read back unchanged, at
    every access width."""
    base, size = t.dma
    width = (1, 2, 4)[case % 3]
    length = t.rng.randrange(1, 4096) * 4
    offset = t.rng.randrange(0, size - length) & ~3
    data = bytes(t.rng.getrandbits(8) for _ in range(length))
    t.rig.write_block(base + offset, data, width)
    t.check("block", expected=data, actual=t.rig.read_block(base + offset, length, width),
            inputs=dict(offset=offset, length=length, width=width))


@test(requires=dict(class_code=0x03, vendor=0x1002))
def ati_card_present(t):
    """Skipped unless an ATI display card is fitted. Shows how a card test
    gets its device: t.device is the card being tested (the test runs once on
    each that matches), t.devices all of them."""
    t.note(f"testing {t.device}")
    t.check("vendor via config space", expected=0x1002, actual=t.rig.cfg_read(t.device.bdf, 0, 2))
