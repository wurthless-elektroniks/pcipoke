# pcipoke: A test suite for reverse engineering PCI video cards

Another day, another AI slop Github repo. This time, it's pcipoke, a test suite
for reverse engineering PCI video cards. It consists of an agent (server) that runs
on an x86 PC with a super minimalist Linux installation, a client which connects
to the agent over good ol' TCP/IP, and test suites both against the harness
(agent/server aspect) and the devices you wish to test.

I had been discussing this with Claude (Opus 5.5 and 5.6) for a while because I was planning
an ATI Rage 128 implementation for MAME, so I could at least play around with the
G3 Blue and White. The implementation that is on the yosemite-slop branch in my MAME
fork mostly was based off 86Box and what drivers were available. However it became
apparent that 86Box's implementation was buggy and didn't implement stuff that was
Mac-specific, so improving the accuracy of the driver and documentation became
necessary.

## WARNING: DO NOT EXPOSE TO THE PUBLIC INTERNET

This test harness requires low-level access to the PCI card under test. That means
full superuser privileges. The communications protocol also runs completely without
authentication and was not designed with security in mind. Exposing this to the public
Internet will 100% guarantee your device gets hacked.

## Basic project structure

- agent is the server-side aspect. It's a Linux i386 application that must be run
  as root. Unfortunately, you will need to compile a custom Linux kernel in order
  to run the agent. See [SETUP.md](SETUP.md) for how to do this.

- client is the Python 3 client interface. 

- protocol.toml describes the protocol over which the agent and client communicate.
  If you want to change the protocol at all, you edit this first, then run
  tools/gen_proto.py to regenerate the protocol files in the agent and client.

- harness-tests is where tests for the agent and client software live. Those are
  sanity checks to make sure everything is built and written correctly.

- device-tests is where your device-specific test suites live. You run these with
  `./pcipoke-test`. An example of how to run it is below.

## Comparing your tests against MAME

If you're developing for MAME and want to compare real register dumps (and thus
real hardware behavior) against the emulator, then tools/mame/pcipoke_replay.lua
is the script for you. It takes the data sent to the PCI card and routes it
through MAME to the appropriate emulated PCI device, then saves the MAME run
results so you can run the comparison.

First, run the test suite against the real card:

```
% ./pcipoke-test device-tests/rage128_2d_host.py --record
rig 10.77.0.2: agent 1, instance 1, boot aa04928f, 9 devices
    ... results omitted ...
total: 91 pass, 5 fail, 0 error, 0 hang, 0 crash, 0 skip
results in results/20261209-131705
recording in results/20261209-131705/stream.txt (+ stream.bin)
```

That gives you the data stream, which, over in your MAME directory, you want
to set as an environment variable:

```
export PCIPOKE_STREAM=/path/to/pcipoke/results/20261209-131705/stream.txt
```

Then, run MAME with the script, and the appropriate driver:

```
./mame pwrmacg3bw \                                                               
  -autoboot_script /path/to/pcipoke/tools/mame/pcipoke_replay.lua \
  -autoboot_delay 10 -window
```

*(Note that autoboot-delay here assumes that pwrmacg3bw's NVRAM is set to drop to
the Open Firmware prompt. You will need to change this depending on the target driver.)*

And that will produce artifacts which you can compare against the real hardware dump:

```
./pcipoke-compare /path/to/pcipoke/results/20261209-131705
```

That then produces test results that you can feed to your AI agent, or analyze all
by your lonesome.

## License

As this is AI generated code, it can't be copyrighted, so it goes to the public domain.
All of the handwritten stuff is public domain also.
