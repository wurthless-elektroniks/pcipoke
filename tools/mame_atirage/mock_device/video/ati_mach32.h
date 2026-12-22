#pragma once
#include "screen.h"
inline std::vector<u8> g_vram;
struct mach64_device
{
	bool started() const { return true; }
	u8 *get_framebuffer_addr() { return g_vram.data(); }
	size_t get_framebuffer_size() const { return g_vram.size(); }
	u32 framebuffer_r(offs_t o, u32) { u32 v; std::memcpy(&v, &g_vram[o * 4], 4); return v; }
	void framebuffer_w(offs_t o, u32 data, u32 mem_mask) { u32 v; std::memcpy(&v, &g_vram[o * 4], 4); COMBINE_DATA(&v); std::memcpy(&g_vram[o * 4], &v, 4); }
	void set_color(int, u32) {}
	void set_screen(char const *) {}
	void set_vram_size(u32) {}
	u32 screen_update(screen_device &, bitmap_rgb32 &, const rectangle &) { return 0; }
	u8 mem_r(offs_t) { return 0; }
	void mem_w(offs_t, u8) {}
	void io_map(address_map &) {}
	u8 ati_port_ext_r(offs_t) { return 0; }
	void ati_port_ext_w(offs_t, u8) {}
};
template <typename... A> void ATIMACH64(A &&...) {}
