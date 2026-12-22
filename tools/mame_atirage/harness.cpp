// MAME's atirage_render.cpp driven like pcipoke's tools/rage2_render.c: same command line, same 2D and register handling,
// the 3D and the front-end scaler through the renderer (built against mock/, the stand-ins for MAME's headers).
//   harness STREAM OUT CARD [START]      env ATR_FAST=1: fast carry mode; ATR_SWAP=1: MAME's byte order
#include "emu.h"
#include "atirage_render.h"
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

enum { VRAM = 4 << 20 };
static std::vector<u8> vram(VRAM);
static u32 regs[256], palette[256];
#define REG(o) regs[(o) >> 2]
static bool iic;

static s32 sx(u32 v, int b) { return util::sext(v, b); }
static int bytes(int code) { return code == 2 ? 1 : code == 6 ? 4 : 2; }
static u32 peek(u32 at, int n)
{
	u32 v = 0;
	for (int i = 0; i < n; i++)
		v |= u32(vram[(at + i) & (VRAM - 1)]) << 8 * i;
	return v;
}
static void poke(u32 at, int n, u32 v) { at &= VRAM - 1; for (int i = 0; i < n; i++) vram[(at + i) & (VRAM - 1)] = v >> 8 * i; }
static u32 surface(int reg, int x, int y, int n) { return (REG(reg) & 0xfffff) * 8 + (y * int((REG(reg) >> 22) * 8) + x) * n; }
static bool scissored(int x, int y)
{
	return x < sx(REG(0x2a0), 13) || x > sx(REG(0x2a4), 13) || y < sx(REG(0x2ac), 15) || y > sx(REG(0x2b0), 15);
}
static struct { int busy, x, y, width, height, column, row; } host;
static void put(int x, int y, u32 v)
{
	int n = bytes(REG(0x2d0) & 15);
	if (scissored(x, y)) return;
	// MAME's 2D engine is in atirage.cpp, which isn't built here: this does what its dst_pixel() does
	u32 at = surface(0x100, x, y, n), mask = REG(0x2c8), old = peek(at, n), source = REG(0x308) >> 24 & 3;
	if (source < ATIRAGE_KEY_TEXEL && atirage_key(REG(0x308), source ? v : old, REG(0x300), REG(0x304) & (n == 4 ? ~0u : (1u << 8 * n) - 1))) return;
	poke(at, n, (old & ~mask) | (atirage_mix(REG(0x2d4) >> 16, v, old) & mask));
}
static void host_data(u32 v)
{
	int n = bytes(REG(0x2d0) >> 16 & 15);
	for (int i = 0; i < 4 / n && host.busy; i++) {
		put(host.x + host.column, host.y + host.row, n == 4 ? v : v >> 8 * n * i & ((1u << 8 * n) - 1));
		if (++host.column == host.width) { host.column = 0; host.busy = ++host.row < host.height; return; }
	}
}
static u32 dst_y_x_2d;
static void rectangle_2d(u32 size)
{
	int x = sx(dst_y_x_2d >> 16, 13), y = sx(dst_y_x_2d, 15), width = size >> 16 & 0x1fff, height = size & 0x7fff;
	int source = REG(0x2d8) >> 8 & 7, n = bytes(REG(0x2d0) >> 8 & 15);
	int sxx = sx(REG(0x18c) >> 16, 13), sy = sx(REG(0x18c), 15);
	if (source == 2) {
		host.busy = width && height;
		host.x = x, host.y = y, host.width = width, host.height = height, host.column = host.row = 0;
		return;
	}
	for (int j = 0; j < height; j++)
		for (int i = 0; i < width; i++)
			put(x + i, y + j, source == 1 ? REG(0x2c4) : peek(surface(0x180, sxx + i, sy + j, n), n));
}

int main(int argc, char **argv)
{
	if (argc != 4 && argc != 5) return 2;
	FILE *f;
	if (argc == 5 && (!(f = fopen(argv[4], "rb")) || fread(vram.data(), 1, VRAM, f) != VRAM || fclose(f))) return 2;
	if (!(f = fopen(argv[1], "rb"))) return 2;
	iic = atoi(argv[3]);
	REG(0x2d4) = 0x00070007;                    // a stream may leave the mix and DAC_CNTL to the harness
	REG(0x0c4) = 0x800;
	bool const fast = getenv("ATR_FAST") && atoi(getenv("ATR_FAST"));
	bool const swap = getenv("ATR_SWAP") && atoi(getenv("ATR_SWAP"));
	running_machine machine;
	atirage_renderer r(machine, vram.data(), VRAM, palette, iic, swap);
	u32 rec[2];
	long kicks = 0;
	while (fread(rec, 8, 1, f) == 1) {
		if (rec[0] >> 31) { r.wait(); vram[rec[0] & (VRAM - 1)] = rec[1]; continue; }
		u32 off = rec[0] & 0x3fc, v = rec[1];
		if (off == 0x1ec) off = 0x350;              // three registers with two addresses
		if (off == 0x1f0) off = 0x3c0;
		if (off == 0x1f4) off = 0x3cc;
		if (off >= 0x200 && off <= 0x21c) { r.wait(); host_data(v); continue; }
		if (!(REG(0x1fc) >> 6 & 3)) {
			static const u32 prot[] = { 0x3c8, 0x3d4, 0x3e0, 0x3f8, 0x3ec, 0x34c, 0x350, 0x354, 0x364, 0x368, 0x36c, 0x1f8 };
			bool p = false;
			for (u32 o : prot) p |= off == o;
			if (p) continue;
		}
		REG(off) = v;
		if (off == 0x350) REG(0x1ec) = v;           // as atirage.cpp keeps them
		bool const scaling = (REG(0x1fc) >> 6 & 3) == 1 && (REG(0x2d8) >> 8 & 7) == 5;
		switch (off) {
		case 0x10c: dst_y_x_2d = v; [[fallthrough]];
		case 0x134: REG(0x104) = v >> 16 & 0x3fff; REG(0x108) = v & 0x7fff; break;
		case 0x2a8: REG(0x2a0) = v & 0x1fff; REG(0x2a4) = v >> 16 & 0x1fff; break;
		case 0x2b4: REG(0x2ac) = v & 0x7fff; REG(0x2b0) = v >> 16 & 0x7fff; break;
		case 0x37c: palette[v >> 24] = v & 0xffffff; r.palette_changed(); break;
		case 0x118:
			REG(0x110) = v >> 16 & 0x3fff; REG(0x114) = v & 0x7fff;
			if (scaling) r.scale(regs, REG(0x0c4), 0xff, !fast);
			else { r.wait(); rectangle_2d(v); }
			break;
		case 0x11c: REG(0x104) = v & 0x3fff; REG(0x110) = v >> 16 & 0x3fff; [[fallthrough]];
		case 0x110: if (scaling) r.scale(regs, REG(0x0c4), 0xff, !fast); break;
		case 0x330: REG(0x130) = v & 0xffff; break;
		case 0x120: r.draw(regs, v, REG(0x0c4), 0xff, !fast); kicks++; break;
		}
	}
	r.wait();
	fclose(f);
	if (!(f = fopen(argv[2], "wb")) || fwrite(vram.data(), 1, VRAM, f) != VRAM || fclose(f)) return 2;
	printf("0 0 0 0\n");
	return 0;
}
