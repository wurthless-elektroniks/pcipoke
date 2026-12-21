#!/usr/bin/env python3
"""Compare what a test run logged on one card with the same run on another.

usage: tools/compare_cards.py RUN              the cards of one run with several cards fitted
       tools/compare_cards.py RUN_A RUN_B      two runs, whenever they were made

  RUN, RUN_A, RUN_B   results directories of ./pcipoke-test: a whole run, or one card's directory
                      in it (results/<run>/<card>). Each side of RUN_A RUN_B may be a
                      comma-separated list, later runs replacing earlier ones case by case
  --out DIR           where to write the report (default RUN/diff-<card A>-<card B>, or
                      RUN_B/diff-<name of RUN_A>)
  --test REGEX        only tests whose name matches (repeatable)
  --known FILE        the known differences (default device-tests/_card_diffs.py)
  --no-known          report every difference as new
  -v                  list every case of each difference

Compares everything the tests logged with t.result() and t.save(), case by case and value by value,
and how each case ended (failures.jsonl). There is no expected value here: a difference isn't an
error, it's something the two cards do differently, or something that varies from run to run.
Differences the known-differences file explains are listed apart from the new ones, so that a new one
stands out; that file's docstring says how to add to it. A known difference is still a difference:
nothing is dropped, and report.tsv has them all.

Cases that passed without logging anything aren't in the results, so only failures show for tests
that use t.check() alone; a test that ran on one side only is always reported.

Files ending in .zlib are compared unpacked.

Writes OUT/summary.txt (what is printed) and OUT/report.tsv (one line per differing value). Exit
status 0 if nothing new differs, 1 if something does, 2 on a usage error.
"""
import argparse
import collections
import importlib.util
import itertools
import json
import os
import re
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
META = ("test", "case", "file", "time", "device", "what", "value")
BAD_OUTCOMES = ("hang", "error", "crash", "fail")
RULE_KEYS = {"name", "why", "chips", "test", "case", "what", "field", "mask", "values", "near", "when"}


class Absent:
    """Stands for a value only the other side has."""
    def __repr__(self):
        return "(absent)"


ABSENT = Absent()


def usage_error(text):
    print(f"compare_cards: {text}", file=sys.stderr)
    sys.exit(2)


# ---------------------------------------------------------------- loading

def unwrap(v):
    """results.jsonl wraps integers as {"value": n, "hex": ...} and bytes as {"bytes": n, "hex": ...}."""
    if isinstance(v, dict):
        if set(v) == {"value", "hex"}:
            return v["value"]
        if set(v) == {"bytes", "hex"} and isinstance(v["bytes"], int):
            return bytes.fromhex(v["hex"])
        return {k: unwrap(x) for k, x in v.items()}
    if isinstance(v, list):
        return [unwrap(x) for x in v]
    return v


class File:
    """A t.save() file, read only when it's compared (a macrun run holds gigabytes of them)."""

    def __init__(self, run, name):
        self.path = os.path.join(run, name)

    def packed(self):
        try:
            with open(self.path, "rb") as f:
                return f.read()
        except OSError as e:
            usage_error(f"{self.path}: {e.strerror}")

    def data(self):
        try:
            return zlib.decompress(self.packed()) if self.path.endswith(".zlib") else self.packed()
        except zlib.error as e:
            usage_error(f"{self.path}: {e}")

    def __ne__(self, other):
        return self.packed() != other.packed() and self.data() != other.data()


class Case:
    def __init__(self):
        self.results = {}           # (what, how many of that name came before) -> {"value": ..., extras}
        self.outcome = None         # hang, error, crash or fail; None = nothing went wrong
        self.message = ""
        self.device = None


class Run:
    """One side of the comparison: {(test, case): Case} from one or more results directories."""

    def __init__(self, dirs):
        self.dirs = dirs
        self.cases = {}
        self.tests = {}             # test -> counts, from summary.json
        self.devices = collections.Counter()
        for d in dirs:
            self.load(d)

    def load(self, path):
        if not os.path.isdir(path):
            usage_error(f"{path}: no such directory")
        cards = card_dirs(path)
        if cards:
            usage_error(f"{path} has results for several cards; name one: {', '.join(cards)}")
        cases = collections.defaultdict(Case)
        seen = collections.Counter()
        found = False
        for name in ("results.jsonl", "failures.jsonl"):
            file = os.path.join(path, name)
            if not os.path.exists(file):
                continue
            found = True
            with open(file) as f:
                for line in f:
                    r = json.loads(line)
                    if r["test"] == "(boot)":
                        continue
                    c = cases[(r["test"], r["case"])]
                    if r.get("device"):
                        c.device = r["device"]
                        self.devices[r["device"]] += 1
                    if name == "results.jsonl":
                        key = (r["test"], r["case"], r["what"])
                        c.results[(r["what"], seen[key])] = self.record(path, r)
                        seen[key] += 1
                    elif r["outcome"] in BAD_OUTCOMES and c.outcome is None:
                        c.outcome, c.message = r["outcome"], r.get("message") or r.get("check", "")
        if not found:
            usage_error(f"{path}: no results.jsonl or failures.jsonl; not a results directory?")
        self.cases.update(cases)
        try:
            with open(os.path.join(path, "summary.json")) as f:
                self.tests.update(json.load(f)["tests"])
        except (OSError, KeyError, ValueError):     # an interrupted run has no summary
            for test, _ in cases:
                self.tests.setdefault(test, None)

    @staticmethod
    def record(path, r):
        out = {k: unwrap(v) for k, v in r.items() if k not in META}
        value = r["value"]
        if r["what"].startswith("file ") and isinstance(value, str):
            out.pop("bytes", None)      # the packed size
            out["(bytes)"] = File(path, value)
        else:
            out["value"] = unwrap(value)
        return out

    @property
    def chip(self):
        """The PCI device ID, if this side is all one kind of card."""
        ids = {device_id(d) for d in self.devices}
        return ids.pop() if len(ids) == 1 else None


def device_id(text):
    m = re.search(r"\b[0-9a-f]{4}:([0-9a-f]{4}) rev", text or "")
    return int(m.group(1), 16) if m else None


def card_dirs(path):
    """The per-card directories of a run with several cards, from its summary.json (or, if the run
    was cut short, by their names)."""
    try:
        with open(os.path.join(path, "summary.json")) as f:
            return list(json.load(f).get("cards", {}))
    except (OSError, ValueError):
        pass
    try:
        return sorted(d for d in os.listdir(path) if re.fullmatch(r"[0-9a-f]{4}-[0-9a-f]{4}_[0-9a-f]{2}-[0-9a-f]{2}\.[0-7]", d))
    except OSError:
        return []


# ---------------------------------------------------------------- comparing

def leaves(a, b, path=""):
    """(field, value in a, value in b) for everything that differs."""
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            yield from leaves(a.get(k, ABSENT), b.get(k, ABSENT), f"{path}.{k}")
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            yield from leaves(x, y, f"{path}[{i}]")
    elif type(a) is not type(b) and not (is_number(a) and is_number(b)) or a != b:
        yield path, a, b


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def record_diffs(ra, rb):
    """The differing fields of one t.result(): inside its value, and its extra fields."""
    for k in sorted(set(ra) | set(rb)):
        yield from leaves(ra.get(k, ABSENT), rb.get(k, ABSENT), "" if k == "value" else k)


def follow(value, field):
    """The value at a field path as leaves() writes it, or ABSENT."""
    for m in re.finditer(r"\.([^.\[]+)|\[(\d+)\]", field):
        try:
            value = value[m.group(1)] if m.group(1) is not None else value[int(m.group(2))]
        except (KeyError, IndexError, TypeError):
            return ABSENT
    return value


class Side:
    """One side of a difference, for a rule's when="""

    def __init__(self, case, chip, field, value):
        self.case, self.device, self.field, self.value = case, chip, field, value

    def at(self, what):
        rec = self.case.results.get((what, 0))
        return ABSENT if rec is None else follow(rec.get("value", ABSENT), self.field)


class Diff:
    def __init__(self, test, case, what, field, a, b, sides):
        self.test, self.case, self.what, self.field, self.a, self.b, self.sides = test, case, what, field, a, b, sides
        self.rule = None


class Rule:
    def __init__(self, spec):
        unknown = set(spec) - RULE_KEYS
        if unknown or "name" not in spec or "why" not in spec:
            usage_error(f"known difference {spec.get('name', spec)!r}: "
                        + (f"unknown {', '.join(sorted(unknown))}" if unknown else "needs name and why"))
        if len([k for k in ("mask", "values", "near", "when") if k in spec]) > 1:
            usage_error(f"known difference {spec['name']!r}: only one of mask, values, near and when")
        self.spec = spec
        self.name, self.why, self.chips = spec["name"], spec["why"], spec.get("chips")
        self.re = {k: re.compile(spec.get(k, ".*"), re.S) for k in ("test", "case", "what", "field")}

    def for_chips(self, a, b):
        return self.chips is None or {a, b} == set(self.chips)

    def ran(self, test, case):
        return bool(self.re["test"].fullmatch(test) and self.re["case"].fullmatch(case or ""))

    def covers(self, d):
        if not (self.ran(d.test, d.case) and self.re["what"].fullmatch(d.what) and self.re["field"].fullmatch(d.field)):
            return False
        s, a, b = self.spec, d.a, d.b
        if "mask" in s:
            return is_int(a) and is_int(b) and (a ^ b) & ~s["mask"] == 0
        if "values" in s:
            return all(x.device in s["values"] and is_int(x.value) and x.value == s["values"][x.device] for x in d.sides)
        if "near" in s:
            fraction, amount = s["near"]
            return is_number(a) and is_number(b) and abs(a - b) <= max(amount, fraction * max(abs(a), abs(b)))
        if "when" in s:
            return bool(s["when"](*d.sides))
        return True


def load_known(path):
    spec = importlib.util.spec_from_file_location("pcipoke_card_diffs", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except OSError as e:
        usage_error(f"{path}: {e}")
    return [Rule(r) for r in module.KNOWN], getattr(module, "OTHER_TOOLS", {})


# ---------------------------------------------------------------- reporting

def show(v):
    if is_int(v):
        return f"{v:#x}" if abs(v) > 9 else str(v)
    if isinstance(v, File):
        return f"a file of {len(v.data())} bytes"
    if isinstance(v, bytes):
        return f"{len(v)} bytes"
    if v is None or v is ABSENT or isinstance(v, (bool, float)):
        return repr(v)
    text = v if isinstance(v, str) else json.dumps(v, default=repr)
    return text if len(text) <= 60 else text[:57] + "..."


def show_pair(a, b):
    if isinstance(a, File) and isinstance(b, File):
        a, b = a.data(), b.data()
    if isinstance(a, bytes) and isinstance(b, bytes):
        bad = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        text = f"{len(bad)} of {min(len(a), len(b))} bytes differ"
        if bad:
            i = bad[0]
            text += f", first at {i:#x}: A {a[i:i + 4].hex()}, B {b[i:i + 4].hex()}"
        return text + (f"; {len(a)} bytes in A, {len(b)} in B" if len(a) != len(b) else "")
    return f"A {show(a)}, B {show(b)}"


def table(head, rows):
    widths = [max(len(str(r[i])) for r in [head] + rows) for i in range(len(head))]
    return ["  " + "  ".join(str(v).ljust(w) if i == 0 else str(v).rjust(w)
                             for i, (v, w) in enumerate(zip(r, widths))).rstrip() for r in [head] + rows]


def some(cases, every, noun="cases"):
    cases = [c if c is not None else "-" for c in dict.fromkeys(cases)]
    return ", ".join(cases) if every or len(cases) <= 4 else ", ".join(cases[:3]) + f", ... ({len(cases)} {noun})"


def compare(a, b, out, rules=(), other_tools=None, only=(), verbose=False):
    """Compare two Runs, write the report into out, return the number of new differences."""
    chips = (a.chip, b.chip)
    rules = [r for r in rules if r.for_chips(*chips)]
    other_tools = other_tools or {}
    elsewhere = {}                  # command -> tests

    def wanted(test):
        if only and not any(re.fullmatch(p, test) for p in only):
            return False
        for pattern, command in other_tools.items():
            if re.fullmatch(pattern, test):
                elsewhere.setdefault(command, {})[test] = True
                return False
        return True

    order = list(dict.fromkeys([t for t, _ in a.cases] + [t for t, _ in b.cases] + list(a.tests) + list(b.tests)))
    tests = [t for t in order if wanted(t)]
    stats = {t: collections.Counter() for t in tests}
    diffs, one_sided, outcomes = [], collections.OrderedDict(), []

    def not_run(run, test):
        counts = run.tests.get(test, {})
        return test not in run.tests or counts is not None and sum(counts.values()) == counts.get("skip", 0)

    for test in tests:
        missing = [side for side, run in (("A", a), ("B", b)) if not_run(run, test) and not any(t == test for t, _ in run.cases)]
        if len(missing) == 1:
            one_sided[(test, "B" if missing == ["A"] else "A")] = None
    for key in dict.fromkeys(list(a.cases) + list(b.cases)):
        test, case = key
        if test not in stats or (test, "A") in one_sided or (test, "B") in one_sided:
            continue
        s, ca, cb = stats[test], a.cases.get(key), b.cases.get(key)
        # A case missing on one side didn't run there, or it logged nothing: then only the other's failure tells
        if ca is None or cb is None:
            have, side = (ca, "A") if cb is None else (cb, "B")
            if have.results:
                s["only " + side] += 1
                one_sided.setdefault((test, side), []).append(case)
                continue
            ca, cb = ca or Case(), cb or Case()
        s["cases"] += 1
        new = known = False
        if ca.outcome != cb.outcome:
            new = True
            outcomes.append((test, case, ca, cb))
        for what in dict.fromkeys(list(ca.results) + list(cb.results)):
            for field, x, y in record_diffs(ca.results.get(what, {}), cb.results.get(what, {})):
                d = Diff(test, case, what[0], field, x, y, (Side(ca, chips[0], field, x), Side(cb, chips[1], field, y)))
                d.rule = next((r for r in rules if r.covers(d)), None)
                diffs.append(d)
                new, known = new or d.rule is None, known or d.rule is not None
        s["new" if new else "known" if known else "same"] += 1

    lines = [f"A = {','.join(a.dirs)}", f"B = {','.join(b.dirs)}"]
    for side, run in (("A", a), ("B", b)):
        lines.append(f"  {side}: " + ("; ".join(run.devices) or "no device named in the results"))
    if stats:
        cols = ("cases", "same", "known", "new", "only A", "only B")
        rows = [[t] + [s[c] for c in cols] for t, s in stats.items()]
        rows.append(["total"] + [sum(s[c] for s in stats.values()) for c in cols])
        lines += ["", "Cases per test: identical, with known differences only, with new ones, run on one side only"]
        lines += table(("test",) + cols, rows)

    new = collections.OrderedDict()
    for d in diffs:
        if d.rule is None:
            new.setdefault((d.test, d.what, re.sub(r"\.\d+(?=[.\[]|$)", ".#", re.sub(r"\[\d+\]", "[]", d.field))), []).append(d)
    if new or outcomes or one_sided:
        lines += ["", "New differences"]
    for (test, side), cases in one_sided.items():
        lines.append(f"  {test}: ran on {side} only" + (f": {some(cases, verbose)}" if cases else ""))
    for test, case, ca, cb in outcomes:
        name = test if case is None else f"{test}[{case}]"
        lines.append(f"  {name}: A {ca.outcome or 'ok'}, B {cb.outcome or 'ok'} ({(ca.message or cb.message)[:100]})")
    for (test, what, field), ds in new.items():
        d = ds[0]
        lines.append(f"  {test}: {what} {field}".rstrip())
        lines.append(f"      {some([x.case for x in ds], verbose)}")
        lines.append(f"      {'' if d.case is None else d.case + ': '}{show_pair(d.a, d.b)}")
    count = len(new) + len(outcomes) + len(one_sided)
    if not count:
        lines += ["", "No new differences"]

    by_name = collections.OrderedDict()
    for d in diffs:
        if d.rule is not None:
            by_name.setdefault(d.rule.name, []).append(d)
    if by_name:
        lines += ["", "Known differences"]
        for name, ds in by_name.items():
            where = dict.fromkeys(d.test for d in ds)
            cases = len({(d.test, d.case) for d in ds})
            lines.append(f"  {name}: {cases} case{'s' * (cases != 1)} of {', '.join(where)}")
            lines.append(f"      {ds[0].rule.why}")
    ran = [k for k in a.cases if k in b.cases and k[0] in stats]
    unseen = [r for r in rules if r.chips and "test" in r.spec and r.name not in by_name and any(r.ran(*k) for k in ran)]
    if unseen:
        lines += ["", "Known differences that didn't show, though their cases ran on both (out of date?)"]
        lines += [f"  {name}" for name in dict.fromkeys(r.name for r in unseen)]
    if elsewhere:
        lines += ["", "Not compared here"]
        lines += [f"  {some(ts, verbose, 'tests')}: use {cmd} {','.join(a.dirs)} {','.join(b.dirs)}" for cmd, ts in elsewhere.items()]

    os.makedirs(out, exist_ok=True)
    text = "\n".join(lines) + "\n"
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write(text)
    with open(os.path.join(out, "report.tsv"), "w") as f:
        f.write("\t".join(("test", "case", "what", "field", "known as", "a", "b")) + "\n")
        for test, case, ca, cb in outcomes:
            f.write("\t".join((test, str(case), "(outcome)", "", "", ca.outcome or "ok", cb.outcome or "ok")) + "\n")
        for d in diffs:
            files = isinstance(d.a, (File, bytes)) and type(d.a) is type(d.b)
            f.write("\t".join(re.sub(r"\s+", " ", x) for x in (
                d.test, str(d.case), d.what, d.field, d.rule.name if d.rule else "",
                show_pair(d.a, d.b) if files else show(d.a), "" if files else show(d.b))) + "\n")
    print(text, end="")
    print(f"\nwritten to {out}/ (summary.txt, report.tsv)")
    return count


# ---------------------------------------------------------------- main

def short_name(path):
    """A results directory's name; for a card's directory, with the run it belongs to."""
    path = os.path.abspath(path)
    parent, name = os.path.split(path)
    return f"{os.path.basename(parent)}-{name}" if name in card_dirs(parent) else name


def main(argv=None):
    p = argparse.ArgumentParser(prog="compare_cards.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter, usage=argparse.SUPPRESS)
    p.add_argument("run", nargs="+", help=argparse.SUPPRESS)
    p.add_argument("--out", help=argparse.SUPPRESS)
    p.add_argument("--test", action="append", default=[], help=argparse.SUPPRESS)
    p.add_argument("--known", default=os.path.join(ROOT, "device-tests", "_card_diffs.py"), help=argparse.SUPPRESS)
    p.add_argument("--no-known", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("-v", action="store_true", help=argparse.SUPPRESS)
    o = p.parse_args(argv)
    if len(o.run) > 2:
        usage_error("give one run, or two to compare")
    rules, other_tools = ([], {}) if o.no_known else load_known(o.known)

    if len(o.run) == 1:
        run = o.run[0].rstrip("/")
        cards = card_dirs(run)
        if len(cards) < 2:
            usage_error(f"{run} doesn't have results for several cards; give two runs to compare")
        jobs = []
        for x, y in itertools.combinations(cards, 2):
            name = f"diff-{x}-{y}"
            out = os.path.join(run, name) if o.out is None else o.out if len(cards) == 2 else os.path.join(o.out, name)
            jobs.append(([os.path.join(run, x)], [os.path.join(run, y)], out))
    else:
        a, b = ([d.rstrip("/") for d in r.split(",") if d] for r in o.run)
        if not a or not b:
            usage_error("empty run name")
        jobs = [(a, b, o.out or os.path.join(b[0], "diff-" + short_name(a[0])))]

    new = 0
    for i, (a, b, out) in enumerate(jobs):
        if i:
            print("\n" + "=" * 100 + "\n")
        new += compare(Run(a), Run(b), out, rules, other_tools, o.test, o.v)
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
