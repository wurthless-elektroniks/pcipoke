"""Run pcipoke tests: ./pcipoke-test [options] FILE_OR_DIR...

Every t.check() that matches is a pass and is only counted. Anything else is
logged, one JSON object per line, to <results>/failures.jsonl:

  fail   a check didn't match (one line per mismatching check)
  error  the test code raised, or the agent refused a command
  hang   a POLL timed out (the card stopped answering as expected); the
         runner then runs the file's setup() again, if it has one, to bring
         the device back, and reboots the rig if that fails, so the next case
         doesn't touch a wedged device (a stuck card can stall the bus)
  crash  the connection to the rig was lost; the runner waits for the rig to
         come back (asking for the reset button if needed), runs setup() again
         and carries on with the next case
  skip   counted, not logged: no matching device, no DMA region, or t.skip()

Values a test logs with t.result() go to <results>/results.jsonl, one line per
result, whatever the case's outcome; files from t.save() go to <results>/files/.

Boot hooks: a _boot.py in a test directory (or next to a test file) defining
boot(rig, state) runs once per rig boot, before the first test and again
whenever the rig comes back from a reboot. state is a dict, shared with tests as
t.boot. If a boot hook fails, the run stops: tests on an unprepared card would
only produce noise.

<results>/summary.json has the counts per test. Exit status is 0 when nothing
failed, errored, hung or crashed.

Options:
  --host/--port   the rig (default $PCIPOKE_HOST / 10.77.0.2)
  --only NAME[:CASE]   run one test, or one case of it (CASE as printed in the log);
                       may be given several times
  --seed N        override every test's seed
  --results DIR   where to write results (default results/<date-time>)
  --list          list the tests and boot hooks and exit
  --no-boot       don't run boot hooks
  --record        record every command sent to the rig, with the rig's answers,
                  into <results>/stream.txt and stream.bin (see pcipoke.stream),
                  marked with the boot hook, setup and case each belongs to.
                  tools/mame/pcipoke_replay.lua replays it in MAME and
                  tools/compare.py compares the two.
"""
import argparse
import datetime
import importlib.util
import json
import os
import re
import sys
import time
import traceback

from . import testing
from .rig import AgentError, Rig, RigLost
from .stream import Recorder
from .testing import CRASH, ERROR, FAIL, HANG, OUTCOMES, PASS, SKIP, Context, SkipCase


def describe_requires(requires):
    """A requires= filter as text: IDs in hex, a collection of IDs as a|b."""
    def one(v):
        if isinstance(v, int):
            return f"{v:#x}"
        if isinstance(v, (list, tuple, set, frozenset)):
            return "|".join(f"{x:#x}" if isinstance(x, int) else str(x) for x in v)
        return str(v)
    return ", ".join(f"{k}={one(v)}" for k, v in requires.items())


def load_tests(paths):
    """Import test files (or every *.py in directories) and return their TestDefs."""
    files = []
    for p in paths:
        if os.path.isdir(p):
            files += sorted(os.path.join(p, f) for f in os.listdir(p)
                            if f.endswith(".py") and not f.startswith("_"))
        else:
            files.append(p)
    tests, names = [], set()
    for n, path in enumerate(files):
        testing._registry.clear()
        modname = f"pcipoke_tests_{n}_{os.path.splitext(os.path.basename(path))[0]}"
        spec = importlib.util.spec_from_file_location(modname, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[modname] = module
        spec.loader.exec_module(module)
        for t in testing._registry:
            if t.name in names:
                raise SystemExit(f"duplicate test name {t.name!r} in {path}")
            names.add(t.name)
            t.module = module
            t.path = path
            tests.append(t)
        testing._registry.clear()
    return tests


class BootFailed(Exception):
    """A boot hook raised; the run can't continue."""


def load_boot_hooks(paths):
    """_boot.py files in the given directories, or next to the given files.
    Returns [(path, boot function)]."""
    dirs = []
    for p in paths:
        d = os.path.abspath(p if os.path.isdir(p) else os.path.dirname(p) or ".")
        if d not in dirs:
            dirs.append(d)
    hooks = []
    for n, d in enumerate(dirs):
        path = os.path.join(d, "_boot.py")
        if not os.path.exists(path):
            continue
        modname = f"pcipoke_boot_{n}"
        spec = importlib.util.spec_from_file_location(modname, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[modname] = module
        spec.loader.exec_module(module)
        fn = getattr(module, "boot", None)
        if not callable(fn):
            raise SystemExit(f"{path} has no boot(rig, state) function")
        hooks.append((path, fn))
    return hooks


def parse_only(items):
    """--only values -> {test name: set of case strings, or None for all}"""
    out = {}
    for item in items or []:
        name, _, case = item.partition(":")
        if case:
            if out.get(name, set()) is not None:
                out.setdefault(name, set()).add(case)
        else:
            out[name] = None
    return out


class Runner:
    def __init__(self, rig, results_dir, seed=None, only=None, out=None, boot_hooks=()):
        self.rig = rig
        self.results_dir = results_dir
        self.seed = seed
        self.only = only or {}
        self.out = out or sys.stdout
        os.makedirs(results_dir, exist_ok=True)
        self.log = open(os.path.join(results_dir, "failures.jsonl"), "w")
        self.summary = {}
        self.shown = 0
        self.boot_hooks = list(boot_hooks)
        self.recorder = None        # set by main() with --record
        self.boot_state = {}
        self.booted_for = None      # boot key the hooks last ran for
        self.boot_runs = 0
        self.results_log = None     # results.jsonl, opened on the first t.result()
        self.results_logged = 0

    def close(self):
        self.log.close()
        if self.results_log:
            self.results_log.close()

    def write_results(self, testdef, case, t):
        """Write what the case logged with t.result() and t.save()."""
        if not t._results:
            return
        if self.results_log is None:
            self.results_log = open(os.path.join(self.results_dir, "results.jsonl"), "w")
        stem = testdef.name + ("" if case is None else f"_{case}")
        for name, data in t._files:
            fn = re.sub(r"[^A-Za-z0-9._-]", "_", f"{stem}_{name}")
            os.makedirs(os.path.join(self.results_dir, "files"), exist_ok=True)
            with open(os.path.join(self.results_dir, "files", fn), "wb") as f:
                f.write(data)
            for rec in t._results:
                if rec["what"] == f"file {name}" and rec["value"] is None:
                    rec["value"] = f"files/{fn}"
                    break
        when = datetime.datetime.now().isoformat(timespec="seconds")
        for rec in t._results:
            line = {"test": testdef.name, "case": None if case is None else str(case),
                    "file": os.path.basename(testdef.path), "time": when}
            if t.device is not None:
                line["device"] = str(t.device)
            line.update(rec)
            self.results_log.write(json.dumps(line) + "\n")
        self.results_log.flush()
        self.results_logged += len(t._results)
        t._results, t._files = [], []

    def say(self, text):
        print(text, file=self.out, flush=True)

    def record(self, testdef, case, outcome, t=None, **extra):
        rec = {"test": testdef.name, "case": None if case is None else str(case), "outcome": outcome,
               "file": os.path.basename(testdef.path), "time": datetime.datetime.now().isoformat(timespec="seconds"),
               "rig": {"boot_id": self.rig.info.boot_id if self.rig.info else None,
                       "agent": self.rig.info.agent_version if self.rig.info else None},
               "seed": self.seed if self.seed is not None else testdef.seed}
        if t is not None and t.device is not None:
            rec["device"] = str(t.device)
        if t is not None and t._notes:
            rec["notes"] = list(t._notes)
        rec.update(extra)
        self.log.write(json.dumps(rec) + "\n")
        self.log.flush()
        if self.shown < 20:
            what = extra.get("check") or extra.get("message", "")
            self.say(f"    {outcome.upper()} {testdef.name}"
                     f"{'' if case is None else f'[{case}]'}: {what}")
            self.shown += 1
            if self.shown == 20:
                self.say("    (further entries only in failures.jsonl)")

    # ---------------------------------------------------------- boot hooks

    @staticmethod
    def _boot_key(info):
        # A real rig is identified by its kernel boot ID. A fake agent keeps the
        # host's boot ID, so its "reboots" show as a new agent instance.
        if info.fake or not info.boot_id_known:
            return (info.boot_id, info.instance)
        return info.boot_id

    def ensure_boot(self):
        """Run the boot hooks if the rig has booted since they last ran."""
        if not self.boot_hooks:
            return
        key = self._boot_key(self.rig.info)
        if key == self.booted_for:
            return
        self.boot_state.clear()
        for path, fn in self.boot_hooks:
            self.say(f"boot setup: {os.path.relpath(path)}")
            if self.recorder:
                self.recorder.section("boot", os.path.relpath(path))
            try:
                fn(self.rig, self.boot_state)
            except RigLost:
                raise
            except Exception as e:
                rec = {"test": "(boot)", "case": None, "outcome": ERROR, "file": os.path.basename(path),
                       "time": datetime.datetime.now().isoformat(timespec="seconds"),
                       "rig": {"boot_id": self.rig.info.boot_id, "agent": self.rig.info.agent_version},
                       "message": repr(e), "traceback": traceback.format_exc()}
                self.log.write(json.dumps(rec) + "\n")
                self.log.flush()
                self.say(f"    ERROR in boot hook {os.path.relpath(path)}: {e!r}")
                raise BootFailed(str(e)) from e
        self.booted_for = key
        self.boot_runs += 1

    # ---------------------------------------------------------- recovery

    def recover(self, testdef, t):
        self.say("    rig lost; waiting for it to come back...")
        info = self.rig.reconnect()
        self.say(f"    rig back: instance {info.instance}, boot {info.boot_id[:8]}")
        self.ensure_boot()
        self.run_setup(testdef, t)

    def after_hang(self, testdef, t):
        """After a timed-out POLL: run setup() again, which should put the
        device back in a known state. If it can't (it times out too), reboot
        the rig rather than let the next case touch a device that may be
        wedged: on the Rage 128, a VRAM access while the engine was stuck hung
        the bus (run 20261209-125506). A file without setup() carries on as
        before."""
        if not getattr(testdef.module, "setup", None):
            return
        try:
            self.run_setup(testdef, t)
            return
        except RigLost:
            raise
        except Exception as e:
            self.say(f"    setup() after the hang failed ({e!r}); rebooting the rig")
        self.rig.reboot()
        self.ensure_boot()
        self.run_setup(testdef, t)

    def run_setup(self, testdef, t):
        setup = getattr(testdef.module, "setup", None)
        if setup:
            if self.recorder:
                self.recorder.section("setup", testdef.name)
            setup(t)

    # ---------------------------------------------------------- running

    def run_test(self, testdef):
        counts = dict.fromkeys(OUTCOMES, 0)
        self.summary[testdef.name] = counts
        selected = self.only.get(testdef.name, None) if self.only else None
        t = Context(self.rig, testdef, self.seed)
        t.boot = self.boot_state
        self.ensure_boot()

        if testdef.requires:
            t.devices = self.rig.info.find(**testdef.requires)
            if not t.devices:
                req = describe_requires(testdef.requires)
                counts[SKIP] = 1
                self.say(f"{testdef.name:<32} skip (no device with {req})")
                return counts
            t.device = t.devices[0]
        if testdef.needs_dma and not self.rig.info.dma:
            counts[SKIP] = 1
            self.say(f"{testdef.name:<32} skip (no DMA region)")
            return counts

        if testdef.reboot == "test":
            self.rig.reboot()
            self.ensure_boot()
        try:
            self.run_setup(testdef, t)
            cases = testdef.cases(t) if callable(testdef.cases) else testdef.cases
            cases = [None] if cases is None else list(cases)
        except RigLost as e:
            counts[CRASH] += 1
            self.record(testdef, None, CRASH, t, message=f"during setup: {e}")
            self.recover(testdef, t)
            return counts
        except Exception as e:
            counts[ERROR] += 1
            self.record(testdef, None, ERROR, t, message=f"during setup: {e!r}",
                        traceback=traceback.format_exc())
            return counts

        for case in cases:
            if selected is not None and str(case) not in selected:
                continue
            if testdef.reboot == "case":
                self.rig.reboot()
                self.ensure_boot()
                self.run_setup(testdef, t)
            outcome = self.run_case(testdef, t, case)
            counts[outcome] += 1
        self.say(f"{testdef.name:<32} " + ", ".join(f"{counts[o]} {o}" for o in OUTCOMES if counts[o])
                 if any(counts.values()) else f"{testdef.name:<32} no cases")
        return counts

    def run_case(self, testdef, t, case):
        try:
            return self._run_case(testdef, t, case)
        finally:
            self.write_results(testdef, case, t)

    def _run_case(self, testdef, t, case):
        t._begin_case(case)
        if self.recorder:
            self.recorder.section("case", testdef.name, case)
        try:
            if testdef.cases is None:
                testdef.fn(t)
            else:
                testdef.fn(t, case)
        except SkipCase:
            return SKIP
        except RigLost as e:
            self.record(testdef, case, CRASH, t, message=str(e))
            try:
                self.recover(testdef, t)
            except BootFailed:
                raise
            except Exception as e2:
                self.say(f"    setup after recovery failed: {e2!r}")
            return CRASH
        except AgentError as e:
            outcome = HANG if e.name == "TIMEOUT" else ERROR
            self.record(testdef, case, outcome, t, message=str(e), agent_error=e.name,
                        detail=hex(e.detail), failed_checks=t._failures)
            if outcome == HANG:
                try:
                    self.after_hang(testdef, t)
                except RigLost as e2:
                    self.say(f"    rig lost while recovering from the hang: {e2}")
                    try:
                        self.recover(testdef, t)
                    except BootFailed:
                        raise
                    except Exception as e3:
                        self.say(f"    setup after recovery failed: {e3!r}")
                except BootFailed:
                    raise
                except Exception as e2:
                    self.say(f"    recovery after the hang failed: {e2!r}")
            return outcome
        except Exception as e:
            self.record(testdef, case, ERROR, t, message=repr(e), traceback=traceback.format_exc(),
                        failed_checks=t._failures)
            return ERROR
        if t._failures:
            for f in t._failures:
                self.record(testdef, case, FAIL, t, **f)
            return FAIL
        return PASS


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pcipoke-test", description="Run pcipoke tests.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("paths", nargs="+", help="test files or directories")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    ap.add_argument("--only", action="append", metavar="NAME[:CASE]")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--results")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--no-boot", action="store_true")
    ap.add_argument("--record", action="store_true",
                    help="record every command into stream.txt/stream.bin in the results directory")
    o = ap.parse_args(argv)

    tests = load_tests(o.paths)
    hooks = [] if o.no_boot else load_boot_hooks(o.paths)
    if o.list:
        for path, _ in hooks:
            print(f"{'(boot hook)':<32} {os.path.relpath(path)}")
        for t in tests:
            req = describe_requires(t.requires)
            print(f"{t.name:<32} {os.path.basename(t.path)}{'  requires ' + req if req else ''}")
        return 0
    only = parse_only(o.only)
    if only:
        unknown = set(only) - {t.name for t in tests}
        if unknown:
            ap.error(f"no such test: {', '.join(sorted(unknown))}")
        tests = [t for t in tests if t.name in only]

    results = o.results or os.path.join("results", datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    rig = Rig(o.host, o.port)
    runner = Runner(rig, results, o.seed, only, boot_hooks=hooks)
    if o.record:
        runner.recorder = rig.recorder = Recorder(results, rig)
    info = rig.info
    runner.say(f"rig {rig.host}: agent {info.agent_version}, instance {info.instance}, boot {info.boot_id[:8]}, "
               f"{len(info.devices)} devices{', FAKE MODE' if info.fake else ''}")
    start = time.time()
    stopped = None
    try:
        for t in tests:
            runner.run_test(t)
    except KeyboardInterrupt:
        runner.say("interrupted")
    except BootFailed as e:
        stopped = f"boot hook failed: {e}"
        runner.say(f"run stopped: {stopped}")
    finally:
        runner.close()
        if runner.recorder:
            runner.recorder.close()
        rig.close()
    totals = dict.fromkeys(OUTCOMES, 0)
    for counts in runner.summary.values():
        for k, v in counts.items():
            totals[k] += v
    with open(os.path.join(results, "summary.json"), "w") as f:
        json.dump({"rig": {"host": rig.host, "boot_id": info.boot_id, "agent": info.agent_version,
                           "fake": info.fake, "devices": [str(d) for d in info.devices]},
                   "seed": o.seed, "only": o.only, "seconds": round(time.time() - start, 1),
                   "boot_hooks": [os.path.relpath(p) for p, _ in hooks], "boot_runs": runner.boot_runs,
                   "stopped": stopped, "recorded": bool(o.record), "results_logged": runner.results_logged,
                   "totals": totals, "tests": runner.summary}, f, indent=1)
    runner.say("total: " + ", ".join(f"{totals[k]} {k}" for k in OUTCOMES))
    runner.say(f"results in {results}"
               + (f" ({runner.results_logged} logged values in results.jsonl)" if runner.results_logged else ""))
    if o.record:
        runner.say(f"recording in {os.path.join(results, 'stream.txt')} (+ stream.bin)")
    bad = totals[FAIL] + totals[ERROR] + totals[HANG] + totals[CRASH]
    return 1 if bad or stopped else 0


if __name__ == "__main__":
    sys.exit(main())
