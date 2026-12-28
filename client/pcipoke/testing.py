"""Writing pcipoke tests.

A test file is a Python module with functions marked @test. Each test runs as
one or more cases; inside a case, every t.check() compares an expected value
with what the hardware actually did. The runner (pcipoke.runner, ./pcipoke-test)
counts matches as passes and logs only the mismatches.

    from pcipoke.testing import test

    @test(requires=dict(vendor=0x1002, device=0x4755), cases=range(100), seed=1)
    def span_direction(t, case):
        tri = random_triangle(t.rng)                 # t.rng is seeded per case
        ...drive the card through t.rig...
        t.check("span start x", expected=model_x(tri), actual=t.rig.read32(...),
                inputs=dict(tri=tri))

Options for @test:
  cases     iterable of case ids, or a function (t) -> iterable; omit for a
            single case. Case ids should be short and printable: ints, strings,
            tuples.
  requires  device filter as for Info.find (vendor, device, class_code, bdf);
            vendor and device may be a collection of IDs, so a test common to
            several models names them all. With several matching cards fitted the
            test runs on each in turn, with the same cases and random inputs:
            t.device is the card being tested, t.devices all that match. Skipped
            when nothing matches.
  needs_dma skip unless the rig has a DMA region
  reboot    None, "test" (reset the rig before the test) or "case" (before every case)
  seed      base for t.rng; a case's generator depends only on (seed, test, case),
            so any single case can be rerun on its own
  name      defaults to the function name

Tests that record what the hardware does rather than judge it (register dumps,
sweeps to analyse later) use t.result(what, value) instead of t.check(): every
result is written to <results>/results.jsonl whatever the case's outcome, and
never fails the case. t.save(name, data) writes bytes to <results>/files/. Such
a case only fails if it can't run (error, hang, crash).

t.option(name, default) is the value given on the command line as --opt NAME=VALUE,
a string, for choices a suite leaves to the person running it.

A module may define setup(t): the runner calls it before a test's first case
and again after the rig had to be recovered (reboot, reconnect).

Once-per-boot work (assigning or enabling a card's address ranges, bringing up
its clocks and memory) goes in a file called _boot.py next to the tests,
defining boot(rig, state). The runner calls it once per rig boot: at the start
of a run, after every reboot, and after recovering from a crash in which the rig
rebooted. Whatever it puts in the state dict is available to tests as t.boot.
"""
import random

PASS, FAIL, ERROR, HANG, CRASH, SKIP = "pass", "fail", "error", "hang", "crash", "skip"
OUTCOMES = (PASS, FAIL, ERROR, HANG, CRASH, SKIP)

# Filled while a test file is imported; the runner takes and resets it.
_registry = []


class TestDef:
    def __init__(self, fn, name, cases, requires, needs_dma, reboot, seed):
        if reboot not in (None, "test", "case"):
            raise ValueError(f"{name}: reboot must be None, 'test' or 'case'")
        self.fn = fn
        self.name = name
        self.cases = cases
        self.requires = dict(requires or {})
        self.needs_dma = needs_dma
        self.reboot = reboot
        self.seed = seed
        self.module = None          # set by the runner

    def __repr__(self):
        return f"<test {self.name}>"


def test(fn=None, *, cases=None, requires=None, needs_dma=False, reboot=None, seed=0, name=None):
    """Mark a function as a test. See the module docstring."""
    def wrap(f):
        _registry.append(TestDef(f, name or f.__name__, cases, requires, needs_dma, reboot, seed))
        return f
    return wrap(fn) if fn is not None else wrap


# Fields every results.jsonl line has; t.result()'s extra fields can't use them
RESULT_FIELDS = frozenset(("test", "case", "file", "time", "device", "what", "value"))


class SkipCase(Exception):
    """Raised by t.skip()."""


def _describe(v):
    """A JSON-friendly description of an expected or actual value."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, int):
        return {"value": v, "hex": hex(v)}
    if isinstance(v, (bytes, bytearray)):
        return {"bytes": len(v), "head": bytes(v[:32]).hex()}
    if isinstance(v, (list, tuple)) and len(v) <= 64:
        return [_describe(x) for x in v]
    if isinstance(v, (str, float)):
        return v
    return repr(v)


def _full(v):
    """A JSON-friendly copy of a result value, kept whole (unlike _describe)."""
    if isinstance(v, bool) or v is None or isinstance(v, (str, float)):
        return v
    if isinstance(v, int):
        return {"value": v, "hex": hex(v)}
    if isinstance(v, (bytes, bytearray)):
        return {"bytes": len(v), "hex": bytes(v).hex()}
    if isinstance(v, (list, tuple)):
        return [_full(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _full(x) for k, x in v.items()}
    return repr(v)


def _bytes_diff(e, a):
    diffs = [i for i in range(min(len(e), len(a))) if e[i] != a[i]]
    out = {"expected_len": len(e), "actual_len": len(a), "differing_bytes": len(diffs)}
    if diffs:
        first = diffs[0]
        lo = max(0, first - 8)
        out["first_diff"] = first
        out["expected_at"] = bytes(e[lo:lo + 32]).hex()
        out["actual_at"] = bytes(a[lo:lo + 32]).hex()
        out["context_offset"] = lo
    return out


class Context:
    """What a test function receives as t."""

    def __init__(self, rig, testdef, run_seed):
        self.rig = rig
        self.test = testdef
        self.run_seed = run_seed
        self.boot = {}              # what _boot.py's boot(rig, state) recorded
        self.devices = []
        self.device = None
        self.case = None
        self.rng = None
        self.options = {}           # --opt NAME=VALUE; read them with option()
        self.options_read = set()
        self._failures = []
        self._notes = []
        self._results = []
        self._files = []

    @property
    def info(self):
        return self.rig.info

    @property
    def dma(self):
        """(base, size) of the DMA region; skips the case if there is none."""
        if not self.rig.info.dma:
            self.skip("the rig has no DMA region")
        return self.rig.info.dma

    def _begin_case(self, case):
        self.case = case
        seed = self.test.seed if self.run_seed is None else self.run_seed
        self.rng = random.Random(f"{seed}:{self.test.name}:{case!r}")
        self._failures = []
        self._notes = []
        self._results = []
        self._files = []

    def option(self, name, default=None):
        """The --opt NAME=VALUE given for this run (a string), or default."""
        self.options_read.add(name)
        return self.options.get(name, default)

    def skip(self, reason):
        raise SkipCase(reason)

    def note(self, text):
        """Attach a line of context to this case's log entry, if it fails."""
        self._notes.append(str(text))

    def result(self, what, value, **extra):
        """Log a value for this case in <results>/results.jsonl. Never fails the
        case, and is written even if the case later errors or hangs. Integers
        are logged with their hex, bytes as hex, lists and dicts recursively;
        extra keyword fields go into the same line."""
        clash = set(extra) & RESULT_FIELDS
        if clash:
            raise ValueError(f"t.result: {', '.join(sorted(clash))} is a reserved field name")
        rec = {"what": str(what), "value": _full(value)}
        for k, v in extra.items():
            rec[k] = _full(v)
        self._results.append(rec)

    def save(self, name, data):
        """Write bytes to <results>/files/<test>[_<case>]_<name> (written with
        the case's results) and log a result pointing at it."""
        self._files.append((str(name), bytes(data)))
        self.result(f"file {name}", None, bytes=len(data))

    def stream_note(self, kind, **fields):
        """Put a hint into the run's recording (./pcipoke-test --record), for
        the tools that compare it with a replay. Does nothing when not
        recording. Known kinds:
          image  the next block read is a picture: format= (8bpp, argb1555,
                 rgb565, rgb888, argb8888) and pitch= (bytes per row); the comparison
                 then writes PNGs of any difference."""
        recorder = getattr(self.rig, "recorder", None)
        if recorder is not None:
            recorder.note(kind, **fields)

    def check(self, what, expected, actual, mask=None, tol=None, inputs=None):
        """Compare expected with actual. Integers may be compared under a mask
        and/or within an absolute tolerance; bytes are compared whole. Returns
        True on a match. A mismatch fails the case but the case keeps running."""
        ok = self._matches(expected, actual, mask, tol)
        if not ok:
            rec = {"check": str(what), "expected": _describe(expected), "actual": _describe(actual)}
            if mask is not None:
                rec["mask"] = hex(mask)
            if tol is not None:
                rec["tolerance"] = tol
            if isinstance(expected, int) and isinstance(actual, int) and not isinstance(expected, bool):
                rec["xor"] = hex(expected ^ actual)
            if isinstance(expected, (bytes, bytearray)) and isinstance(actual, (bytes, bytearray)):
                rec["diff"] = _bytes_diff(expected, actual)
            if inputs is not None:
                rec["inputs"] = {k: _describe(v) for k, v in inputs.items()} if isinstance(inputs, dict) \
                    else _describe(inputs)
            self._failures.append(rec)
        return ok

    @staticmethod
    def _matches(e, a, mask, tol):
        if isinstance(e, int) and isinstance(a, int) and not isinstance(e, bool):
            if mask is not None:
                e, a = e & mask, a & mask
            if tol is not None:
                return abs(e - a) <= tol
            return e == a
        if mask is not None or tol is not None:
            raise TypeError("mask and tol only apply to integers")
        if isinstance(e, (bytes, bytearray)) and isinstance(a, (bytes, bytearray)):
            return bytes(e) == bytes(a)
        return e == a
