#!/usr/bin/env python3
"""Run a pcipoke report with the MAME renderer (harness) in place of rage2_render.c:  withharness.py TOOL.py ARGS...
env HARNESS=path: another harness with the same command line, such as mach64_86box/build/harness"""
import os, runpy, sys, tempfile
TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)
import rage2_render  # noqa: E402
EXE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build", os.environ.get("HARNESS", "harness"))
def init(self, source=None):
    self.dir = tempfile.mkdtemp(); self.exe = EXE
    self.vram, self.pixels, self.cl8, self.read_above, self.outside = b"", 0, False, False, 0
rage2_render.Renderer.__init__ = init
tool = sys.argv[1]
sys.argv = sys.argv[1:]
runpy.run_path(os.path.join(TOOLS, tool), run_name="__main__")
