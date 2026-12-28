#!/usr/bin/env python3
"""Tests for the test runner, against fake-mode agents it starts itself.

    python3 harness-tests/runner_test.py
"""
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
from pcipoke import Rig  # noqa: E402
from pcipoke.runner import BootFailed, Runner, load_boot_hooks, load_tests, parse_only, main  # noqa: E402

AGENT = os.path.join(ROOT, "agent", "pcipoke-agent-fake")
failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_agent(port):
    proc = subprocess.Popen([AGENT, "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("agent didn't start")


TESTS = '''
from pcipoke.testing import test

SETUP_CALLS = []

def setup(t):
    SETUP_CALLS.append(t.test.name)

@test
def sees_boot_state(t):
    t.check("boot state", expected=t.info.instance, actual=t.boot.get("instance"))

@test(cases=range(5))
def all_pass(t, case):
    t.rig.write32(0x1000 + 4 * case, case)
    t.check("readback", expected=case, actual=t.rig.read32(0x1000 + 4 * case))

@test(cases=range(4), seed=7)
def some_fail(t, case):
    v = t.rng.getrandbits(32)
    t.check("rng value", expected=v if case != 2 else v ^ 0x10, actual=v)
    t.check("masked ok", expected=0x1234, actual=0xFF34, mask=0xFF)
    t.check("tolerance ok", expected=100, actual=103, tol=3)
    if case == 3:
        t.note("bytes case")
        t.check("bytes", expected=b"abcdefgh", actual=b"abcXefgh")

@test
def raises_error(t):
    raise ValueError("test code bug")

@test
def agent_refuses(t):
    t.rig.read32(0x1002)

@test
def card_hangs(t):
    t.rig.write32(0x2000, 0)
    t.rig.poll(0x2000, mask=1, expect=1, timeout_us=1000)

@test(cases=range(3))
def rig_dies(t, case):
    if case == 1:
        t.rig.reboot(wait=False)          # fake agent exits
    t.check("alive", expected=1, actual=1 if t.rig.read32(0) is not None else 0)

@test(cases=range(3))
def skips_one(t, case):
    if case == 1:
        t.skip("not applicable")
    t.check("x", expected=1, actual=1)

@test(requires=dict(vendor=0x5333))
def needs_s3(t):
    t.check("never", expected=0, actual=1)

@test(reboot="case", cases=range(2))
def reboots_each_case(t, case):
    t.check("fresh instance", expected=True, actual=t.info.instance > 0)
'''

port = free_port()
agent = start_agent(port)
restarts = []


def restart(rig):
    global agent
    restarts.append(time.time())
    agent = start_agent(port)


BOOT = '''
CALLS = []

def boot(rig, state):
    CALLS.append(rig.info.instance)
    state["instance"] = rig.info.instance
'''

tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "runner_cases.py")
with open(path, "w") as f:
    f.write(TESTS)
with open(os.path.join(tmp, "_boot.py"), "w") as f:
    f.write(BOOT)

tests = load_tests([path])
hooks = load_boot_hooks([path])
check(len(hooks) == 1 and hooks[0][0].endswith("_boot.py"), "load_boot_hooks finds _boot.py next to the tests")
check([t.name for t in tests] == ["sees_boot_state", "all_pass", "some_fail", "raises_error", "agent_refuses", "card_hangs",
                                  "rig_dies", "skips_one", "needs_s3", "reboots_each_case"], "load_tests finds every test")

rig = Rig("127.0.0.1", port, boot_timeout=1.5, on_unresponsive=restart)
results = os.path.join(tmp, "results")
out = io.StringIO()
runner = Runner(rig, results, out=out, boot_hooks=hooks)
counts = {t.name: runner.run_test(t) for t in tests}
runner.close()


def c(name, **expected):
    got = {k: v for k, v in counts[name].items() if v}
    return got == expected


check(c("sees_boot_state", **{"pass": 1}), "tests see the boot hook's state as t.boot")
check(c("all_pass", **{"pass": 5}), "all_pass: 5 pass")
check(c("some_fail", **{"pass": 2, "fail": 2}), "some_fail: 2 pass, 2 fail")
check(c("raises_error", error=1), "raises_error: error")
check(c("agent_refuses", error=1), "agent_refuses: AgentError -> error")
check(c("card_hangs", hang=1), "card_hangs: POLL timeout -> hang")
check(c("rig_dies", **{"pass": 2, "crash": 1}), "rig_dies: crash, recovered, later case passes")
check(c("skips_one", **{"pass": 2, "skip": 1}), "skips_one: t.skip()")
check(c("needs_s3", skip=1), "needs_s3: skipped, no matching device")
check(c("reboots_each_case", **{"pass": 2}), "reboots_each_case: reboot before each case")
module = tests[0].module
check(module.SETUP_CALLS.count("rig_dies") == 2, "setup() ran again after recovery")
check(len(restarts) >= 3, f"rig restarted {len(restarts)} times (crash + two case reboots)")
boot_calls = sys.modules[next(k for k in sys.modules if k.startswith("pcipoke_boot_"))].CALLS
check(runner.boot_runs == 4 and len(boot_calls) == 4 and len(set(boot_calls)) == 4,
      f"boot hook ran once per boot: start, after the crash, before each rebooting case ({boot_calls})")

log = [json.loads(line) for line in open(os.path.join(results, "failures.jsonl"))]
outcomes = sorted(r["outcome"] for r in log)
check(outcomes == ["crash", "error", "error", "fail", "fail", "hang"],
      f"failures.jsonl holds only the deviations: {outcomes}")
fails = [r for r in log if r["outcome"] == "fail"]
rng_fail = next(r for r in fails if r["check"] == "rng value")
check(rng_fail["case"] == "2" and rng_fail["xor"] == "0x10", "fail record: case and xor")
bytes_fail = next(r for r in fails if r["check"] == "bytes")
check(bytes_fail["diff"]["first_diff"] == 3 and bytes_fail["diff"]["differing_bytes"] == 1
      and bytes_fail["notes"] == ["bytes case"], "fail record: bytes diff and notes")
hang = next(r for r in log if r["outcome"] == "hang")
check(hang["agent_error"] == "TIMEOUT" and hang["test"] == "card_hangs", "hang record")
err = next(r for r in log if r["test"] == "raises_error")
check("ValueError" in err["message"] and "traceback" in err, "error record has the traceback")
check(all("rig" in r and "seed" in r for r in log), "every record names the rig boot and seed")
check("FAIL some_fail[2]" in out.getvalue(), "failures echoed on the console")

# Rerunning one case reproduces its random inputs exactly.
out2 = io.StringIO()
runner2 = Runner(rig, os.path.join(tmp, "rerun"), only=parse_only(["some_fail:2"]), out=out2)
cnt = runner2.run_test(next(t for t in tests if t.name == "some_fail"))
runner2.close()
rerun = [json.loads(line) for line in open(os.path.join(tmp, "rerun", "failures.jsonl"))]
check(cnt["fail"] == 1 and cnt["pass"] == 0 and rerun[0]["actual"] == rng_fail["actual"],
      "--only some_fail:2 reruns just that case with the same random value")
check(parse_only(["a", "b:1", "b:2", "a:3"]) == {"a": None, "b": {"1", "2"}}, "parse_only")

# A failing boot hook stops the run.
bad_dir = tempfile.mkdtemp()
with open(os.path.join(bad_dir, "_boot.py"), "w") as f:
    f.write("def boot(rig, state):\n    raise RuntimeError('card missing its clock')\n")
with open(os.path.join(bad_dir, "t.py"), "w") as f:
    f.write("from pcipoke.testing import test\n@test\ndef never(t):\n    t.check('x', 1, 1)\n")
bad_runner = Runner(rig, os.path.join(bad_dir, "results"), out=io.StringIO(), boot_hooks=load_boot_hooks([bad_dir]))
stopped = None
try:
    bad_runner.run_test(load_tests([bad_dir])[0])
except BootFailed as e:
    stopped = str(e)
bad_runner.close()
blog = [json.loads(line) for line in open(os.path.join(bad_dir, "results", "failures.jsonl"))]
check(stopped == "card missing its clock" and blog[0]["test"] == "(boot)" and blog[0]["outcome"] == "error",
      "failing boot hook stops the run and is logged as (boot)")

# Command line: --list, exit status, summary file.
rig.close()
env_out = io.StringIO()
sys.stdout, saved = env_out, sys.stdout
try:
    code_list = main([path, "--list", "--host", "127.0.0.1", "--port", str(port)])
    code_ok = main([path, "--only", "all_pass", "--host", "127.0.0.1", "--port", str(port),
                    "--results", os.path.join(tmp, "cli_ok")])
    code_bad = main([path, "--only", "some_fail", "--host", "127.0.0.1", "--port", str(port),
                     "--results", os.path.join(tmp, "cli_bad")])
finally:
    sys.stdout = saved
check(code_list == 0 and "needs_s3" in env_out.getvalue() and "(boot hook)" in env_out.getvalue(), "--list")
check(code_ok == 0 and code_bad == 1, "exit status 0 when clean, 1 with failures")
summary = json.load(open(os.path.join(tmp, "cli_bad", "summary.json")))
check(summary["totals"]["fail"] == 2 and summary["tests"]["some_fail"]["pass"] == 2, "summary.json totals")
check(summary["boot_runs"] == 1 and summary["boot_hooks"], "summary.json records the boot hook runs")

# --opt reaches the tests as t.option(); one no test asks for is pointed out.
with open(os.path.join(tmp, "opt.py"), "w") as f:
    f.write("from pcipoke.testing import test\n@test\ndef takes(t):\n"
            "    t.check('given', 'a=b', t.option('one'))\n    t.check('default', 'x', t.option('two', 'x'))\n")
sys.stdout = out = io.StringIO()
try:
    code_opt = main([os.path.join(tmp, "opt.py"), "--no-boot", "--opt", "one=a=b", "--opt", "typo=1", "--host", "127.0.0.1",
                     "--port", str(port), "--results", os.path.join(tmp, "cli_opt")])
finally:
    sys.stdout = saved
check(code_opt == 0 and "takes --opt typo\n" in out.getvalue(), "--opt, with a warning for one nothing takes")
check(json.load(open(os.path.join(tmp, "cli_opt", "summary.json")))["options"] == {"one": "a=b", "typo": "1"},
      "summary.json records the options")

agent.kill()
print(f"\n{failures} failure(s)")
sys.exit(1 if failures else 0)
