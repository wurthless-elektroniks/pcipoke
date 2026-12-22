// Stand-in for MAME's emu.h with enough of the device model to compile atirage.cpp whole, for player.cpp.  Drawing and
// registers are real; screens, address maps, PCI and ports do nothing.
#pragma once
// the renderer's stand-in, except for the two classes that need more here
#define running_machine renderer_only_machine
#define rectangle renderer_only_rectangle
#include "../mock/emu.h"
#undef running_machine
#undef rectangle
#include <algorithm>
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>
#include <memory>
#include <string>
#include <system_error>
#include <vector>

using offs_t = u32;
#define COMBINE_DATA(p) (*(p) = (*(p) & ~mem_mask) | (data & mem_mask))
#define ACCESSING_BITS_16_23 ((mem_mask & 0x00ff0000) != 0)
#define ACCESSING_BITS_24_31 ((mem_mask & 0xff000000) != 0)
#define FUNC(x) &x, #x
#define DEF_STR(x) #x
template <typename D, typename B> D downcast(B b) { return static_cast<D>(b); }
template <typename... A> void osd_printf_info(A &&...) {}

// takes any call and any chain of calls
struct sink
{
	template <typename... A> sink &operator()(A &&...) { return *this; }
	template <typename... A> sink &rw(A &&...) { return *this; }
	template <typename... A> sink &m(A &&...) { return *this; }
	sink &mirror(offs_t) { return *this; }
};
using address_map = sink;
struct machine_config {};
struct XTAL { XTAL(double) {} };
constexpr double operator""_MHz_XTAL(long double v) { return double(v); }

struct attotime
{
	double s = 0;
	static attotime const zero;
	static attotime from_ticks(u64 n, u32 hz) { return attotime{ hz ? double(n) / hz : 0 }; }
	double as_double() const { return s; }
	attotime operator+(attotime o) const { return attotime{ s + o.s }; }
	attotime operator-(attotime o) const { return attotime{ s - o.s }; }
	bool operator<(attotime o) const { return s < o.s; }
};
inline attotime const attotime::zero{};

struct emu_options { char const *snapshot_directory() const { return "."; } };
class emu_file;
struct video_manager { std::error_condition open_next(emu_file &file, char const *extension, u32 = 0); };
struct machine_state { attotime now; emu_options options; video_manager video; };
inline machine_state g_machine;
struct running_machine
{
	attotime time() const { return g_machine.now; }
	emu_options &options() { return g_machine.options; }
	video_manager &video() { return g_machine.video; }
	template <typename... A> void popmessage(A &&...) {}
	bool side_effects_disabled() const { return false; }
};

using device_type = int;
#define DECLARE_DEVICE_TYPE(T, C) constexpr int T = 0;
#define DEFINE_DEVICE_TYPE(T, C, S, N)
struct bitmap_rgb32 { u32 px[4096]; u32 &pix(int, int x) { return px[x]; } template <typename... A> void fill(A &&...) {} };
struct rectangle
{
	int l = 0, r = 0, t = 0, b = 0;
	constexpr rectangle() {}
	constexpr rectangle(int left, int right, int top, int bottom) : l(left), r(right), t(top), b(bottom) {}
	int left() const { return l; }
	int right() const { return r; }
	int top() const { return t; }
	int bottom() const { return b; }
};
struct device_missing_dependencies {};

struct ioport_value_source { u32 value = 0; u32 read() const { return value; } };
inline ioport_value_source g_config;
struct required_ioport { template <typename... A> required_ioport(A &&...) {} ioport_value_source *operator->() const { return &g_config; } };
using ioport_constructor = void (*)();
#define INPUT_PORTS_START(n) void ioport_##n() {
#define INPUT_PORTS_END }
#define INPUT_PORTS_NAME(n) &ioport_##n
#define PORT_START(x)
#define PORT_CONFNAME(...)
#define PORT_CONFSETTING(...)

template <typename T> struct callback
{
	template <typename... A> callback(A &&...) {}
	callback &bind() { return *this; }
	T operator()() { return T(~0); }
	void operator()(u32) {}
	template <typename... A> void set(A &&...) {}
};
using devcb_read16 = callback<u16>; using devcb_read8 = callback<u8>;
using devcb_write16 = callback<u16>; using devcb_write8 = callback<u8>; using devcb_write_line = callback<int>;
enum { CLEAR_LINE, ASSERT_LINE };

template <typename T> struct required_device
{
	template <typename... A> required_device(A &&...) {}
	T *target() const { static T one; return &one; }
	T *operator->() const { return target(); }
	T &operator*() const { return *target(); }
	operator T &() const { return *target(); }
};
struct memory_region { u8 *base() const { return nullptr; } };
struct required_memory_region { template <typename... A> required_memory_region(A &&...) {} memory_region *operator->() const { return nullptr; } };
struct tiny_rom_entry {};
#define ROM_START(n) static tiny_rom_entry const rom_##n[] = { {}
#define ROM_REGION32_LE(...)
#define ROM_SYSTEM_BIOS(...)
#define ROMX_LOAD(...)
#define ROM_END };
#define ROM_NAME(n) rom_##n

struct address_space { template <typename... A> void install_readwrite_handler(A &&...) {} template <typename... A> void install_device(A &&...) {} };
struct read8sm_delegate { template <typename... A> read8sm_delegate(A &&...) {} };
struct write8sm_delegate { template <typename... A> write8sm_delegate(A &&...) {} };
