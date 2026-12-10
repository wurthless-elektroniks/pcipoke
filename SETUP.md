# pcipoke setup tutorial

So you've decided to reverse engineer hardware with pcipoke. Excellent choice.
Hope you have a few hours to muddle about with old hardware and C compilers.

## Shit ya need

At the minimum, you will need the following hardware:
- The "rig": An x86 PC with the appropriate expansion slot interface (usually PCI), and a LAN port
- The "client": Any Python 3-capable desktop with LAN
- The card to be tested
- All necessary glue components (Ethernet cables, interfaces, etc.)

The rig should be PC hardware with an integrated graphics option. The PowerPC Macs are no gos because
Open Firmware will attempt to initialize them at boot time. A PC BIOS will also attempt to do this,
and that is why your PC needs integrated graphics: so you can force integrated graphics at boot time
and leave the card uninitialized.

The rig, in my setup, is a P6IWP-Fe recycled from a Megatouch Force. It has two PCI slots (of which
I'm only using one), integrated 100 mbit Ethernet and USB, and 64 MB of SDRAM. For ease of development,
and also because I don't feel like cannibalizing any more IDE drives, I use PXE to boot it into Linux.

The client machine is whatever hardware you have available. You just need to make sure it can reach the rig
over Ethernet somehow.

The card is, of course, the video card to be tested. As mentioned, you should take all steps necessary
to prevent the BIOS from initializing it. Using a Mac PCI card against a PC will tell you if you did
it right, because if the BIOS attempts to initialize a Mac PCI card, it will crash (long-short-short error
beep pattern). Also, it's a good idea to make sure the video ROM can be switched back on in case any
of your tests need the video ROM to initialize the card.

## Setting up Linux on the rig

This is the most painful part of the whole process and I really can't explain any of this nonsense
so I'll throw together some ground rules.

The Linux installation must be as minimalist as possible. That means a minimal kernel and ramdisk.
If you try using any distro, it will load a ton of unnecessary junk at boot and it will most likely
try to initialize the card under test. For this reason, it's best to roll your own kernel, and
to keep yourself sane, remember that it is best to build a Linux inside of a Linux. If you think
AI is the greatest thing ever, then you should have an AI agent that will help you set all of this
up. Otherwise you'll have to Google a lot of things. And get AI search results. I kind of hate it here.

At the bare minimum, you MUST compile the kernel with the following options. If you don't know what
any of these mean, or don't know the security implications of running any of this as root
(which the agent requires), you should not be using this software.

- CONFIG_DEVMEM=y (so the agent can access the BARs and reserved DMA region directly)
- Disable CONFIG_STRICT_DEVMEM
- CONFIG_X86_IOPL_IOPERM=y (so PCI I/O config space can be accessed)
- CONFIG_PCI, CONFIG_SYSFS both enabled
- CONFIG_DEVTMPFS (so /dev/mem can be accessed)
- NET and INET (so you have Ethernet/IP access)
- BINFMT_ELF (so that the agent executable, in ELF format, can be run at all)

How you get Linux to boot and start the agent is ultimately up to you. PXE works wonders and
that is the assumption Claude took when writing the code. There should be guides online for
how to set up a PXE server with dnsmasq to boot your mini-Linux.

If you choose the PXE boot option on macOS, note that the setup is a little finicky. I
use a TP-Link USB to Ethernet adapter that supports crossover mode natively, but macOS
does not initialize the interface until the cable is connected (i.e., both machines are
powered on). In that case, dnsmasq will not even be able to see the interface and complain.
dnsmasq also requires you to `bind-interface` on macOS so getting the link up before starting
dnsmasq is pretty much non-negotiable.

As a sample, my pxelinux.cfg/default looks like this:

```
DEFAULT pcipoke
PROMPT 0
TIMEOUT 0
LABEL pcipoke
  KERNEL bzImage
  INITRD initramfs.cpio.gz
  APPEND ip=10.77.0.2::10.77.0.1:255.255.255.0::eth0:off console=tty0 netconsole=@10.77.0.2/eth0,6666@10.77.0.1/ panic=5 reboot=pci memmap=8M$24M
```

IMPORTANT! memmap MUST be passed to the kernel so that the agent gets some RAM that it knows will
not be accessed by anything other than itself and the PCI card. The agent will fatalerror if it can't
get the memory and I/O access it needs. In this example, the Linux environment is so minimal that we
only need 24 MB for the OS and 8 MB for the PCI DMA work region.

If you decide to boot this off physical media (USB, CD, hard drives and so on), the agent
can broadcast a beacon to the local LAN so that the client knows where to find it.
To use that, compile the Linux kernel with IP_MULTICAST enabled, then pass `-b`
as an argument to the agent. I have not tested this, but it might work for you.

Once the agent is setup and running, you should be able to connect to it on the client.
By default, the client assumes you'll be 10.77.0.1 and the rig will be 10.77.0.2. Then all you have
to do is run:

```
./pcipoke info
```

Then the client should connect to the rig and print some lovely information,
including PCI device IDs. If you get that far, then you deserve a pat on the back.
Now you can burn tokens reverse engineering a graphics card. Or, God forbid,
you are enough of a masochist who actually enjoys writing test cases.
