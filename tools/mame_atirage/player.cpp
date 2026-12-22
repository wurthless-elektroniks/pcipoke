// Plays a 3D capture (MAME's atirage_capture.h) back through MAME's whole atirage device, built outside MAME against
// mock_device/ and mock/.  tools/atirage_capture.py runs it.
//
//   player play CAPTURE [options]    from the capture's first state through its writes; then compares with its last state
//     --until N     stop before record N (and compare nothing)
//     --out FILE    VRAM afterwards
//     --draws FILE  one line for each operation that draws and each vertical blank, tab separated, see LISTED
//     --watch A:N   print the records that change the N bytes of VRAM at A (hexadecimal, up to 8 bytes)
//     --regs FILE   register block 0 and the palette afterwards, 512 little-endian words
//     --clean N     the exact carry mode whatever the capture used, with the carry 0 at record N, as on a card after an engine
//                   reset; compares nothing
//   player make STREAM CARD          a capture (to $CAPTURE) of a stream for harness.cpp: a test of both ends
#include <array>
#include <deque>
#include <functional>
#include <map>
#include <sstream>
#include "emu.h"
#define private public
#define protected public
#include "atirage.cpp"
#undef private
#undef protected

static std::vector<u32> load(char const *name)
{
	std::vector<u32> words;
	if (std::FILE *const f = std::fopen(name, "rb"))
	{
		std::fseek(f, 0, SEEK_END);
		words.resize(std::ftell(f) / 4);
		std::fseek(f, 0, SEEK_SET);
		if (std::fread(words.data(), 4, words.size(), f) != words.size())
			words.clear();
		std::fclose(f);
	}
	return words;
}

static std::unique_ptr<atirage_device> make_device(u32 chip)
{
	machine_config config;
	std::unique_ptr<atirage_device> device;
	if ((chip & 0xffff) == 0x4756)
		device = std::make_unique<atirageiic_device>(config, "atirage", nullptr, 0);
	else if ((chip & 0xffff) == 0x4754)
		device = std::make_unique<atirageii_device>(config, "atirage", nullptr, 0);
	else
		device = std::make_unique<atirageiidvd_device>(config, "atirage", nullptr, 0);
	device->device_start();
	return device;
}

// record, frame, operation, then registers in hexadecimal, as they are when it starts
static u32 const LISTED[] = { 0x100, 0x104, 0x108, 0x110, 0x114, 0x130, 0x148, 0x14c, 0x180, 0x1fc, 0x2a0, 0x2a4, 0x2ac, 0x2b0, 0x2c4, 0x2c8,
		0x2d0, 0x2d4, 0x2d8, 0x300, 0x304, 0x308, 0x370, 0x1c0, 0x1c4, 0x1c8, 0x1cc, 0x1d0, 0x1d4, 0x1d8, 0x1dc, 0x1e0, 0x1e4, 0x1e8,
		0x124, 0x128, 0x12c, 0x138, 0x13c, 0x140, 0x340, 0x344, 0x348, 0x34c, 0x350, 0x354, 0x358, 0x35c, 0x360, 0x364, 0x368, 0x36c,
		0x3c0, 0x3c4, 0x3c8, 0x3cc, 0x3d0, 0x3d4, 0x3d8, 0x3dc, 0x3e0, 0x3e4, 0x3e8, 0x3ec, 0x3f0, 0x3f4, 0x3f8, 0x0c4 };

static char const *operation(atirage_device const &device, u32 offset, u32 data)
{
	u32 const fcn = BIT(device.m_regs0[SCALE_3D_CNTL], 6, 2);
	switch (offset)
	{
		case 0x120: return (fcn < 2) ? "2d-line" : BIT(data, 15) ? "trap" : "line";
		case 0x110: case 0x118: case 0x11c:
			switch (BIT(device.m_regs0[DP_SRC], 16, 3) ? 8 : BIT(device.m_regs0[DP_SRC], 8, 3))
			{
				case SRC_HOST: return "host";
				case SRC_BLIT: return "copy";
				case SRC_SCALER_3D: return (fcn == 1) ? "scale" : "rect";
				case 8: return "mono";
				default: return "fill";
			}
	}
	return nullptr;
}

static int play(int argc, char **argv)
{
	size_t until = ~size_t(0);
	char const *out = nullptr, *draws = nullptr, *registers_out = nullptr;
	bool compare = true, exact = false;
	size_t clean = 0;
	std::vector<std::pair<u32, u32>> watches;
	for (int i = 3; i + 1 < argc; i += 2)
	{
		std::string const option(argv[i]);
		if (option == "--until")
			until = std::strtoull(argv[i + 1], nullptr, 0), compare = false;
		else if (option == "--out")
			out = argv[i + 1];
		else if (option == "--draws")
			draws = argv[i + 1];
		else if (option == "--regs")
			registers_out = argv[i + 1];
		else if (option == "--clean")
			clean = std::strtoull(argv[i + 1], nullptr, 0), exact = true, compare = false;
		else if (option == "--watch")
		{
			unsigned a = 0, n = 0;
			if (std::sscanf(argv[i + 1], "%x:%u", &a, &n) != 2 || !n || n > 8)
				return 2;
			watches.emplace_back(a, n);
		}
		else
			return 2;
	}

	std::vector<u32> const words = load(argv[2]);
	if (words.size() < 4 || words[0] != atirage_capture::MAGIC || words[1] != atirage_capture::VERSION)
	{
		std::fprintf(stderr, "not a capture: %s\n", argv[2]);
		return 1;
	}
	g_vram.assign(words[3], 0);
	std::unique_ptr<atirage_device> const device = make_device(words[2]);
	std::FILE *const list = draws ? std::fopen(draws, "w") : nullptr;
	if (list)
	{
		std::fprintf(list, "record\tframe\top\tlength");
		for (u32 const r : LISTED)
			std::fprintf(list, "\t%03x", r);
		std::fprintf(list, "\n");
	}

	std::map<u32, std::pair<u32 const *, u32>> blocks;
	size_t n = 0, writes = 0;
	u32 frame = 0;
	auto const watched = [&watches] (size_t i) { u64 v = 0; std::memcpy(&v, &g_vram[watches[i].first], watches[i].second); return v; };
	std::vector<u64> seen(watches.size());
	for (size_t at = 4; at + 3 <= words.size() && n < until; n++)
	{
		u32 const kind = words[at] >> 28, offset = words[at] & 0x0fffffff, mask = words[at + 1], data = words[at + 2];
		at += 3;
		if (exact && n == clean)
		{
			device->sync_3d("clean");
			device->m_renderer->m_carry = { 0, 0, 0 };
		}
		switch (kind)
		{
			case atirage_capture::REG0:
				if (list)
				{
					if (char const *const op = operation(*device, offset, data))
					{
						u32 const size = offset == 0x118 || offset == 0x120 ? data : 0;
						std::fprintf(list, "%zu\t%u\t%s\t%08x", n, frame, op, offset == 0x110 ? (data << 16) | device->m_regs0[DST_HEIGHT] : size);
						for (u32 const r : LISTED)
							std::fprintf(list, "\t%x", device->m_regs0[r >> 2]);
						std::fprintf(list, "\n");
					}
				}
				device->regs_0_write(offset >> 2, data, mask);
				writes++;
				break;
			case atirage_capture::REG1: device->regs_1_write(offset >> 2, data, mask); break;
			case atirage_capture::VRAM: device->framebuffer_w(offset >> 2, data, mask); break;
			case atirage_capture::FRAME:
				frame = offset;
				if (list)
				{
					// the end of a frame: what the screen shows, in the registers' columns DST_OFF_PITCH and DP_PIX_WIDTH
					std::fprintf(list, "%zu\t%u\tvblank\t%08x", n, frame, data);
					for (u32 const r : LISTED)
						std::fprintf(list, "\t%x", (r == 0x100) ? device->m_regs0[CRTC_OFF_PITCH] : (r == 0x2d0) ? BIT(device->m_regs0[CRTC_GEN_CNTL], 8, 3) : 0);
					std::fprintf(list, "\n");
				}
				break;
			case atirage_capture::BLOCK:
				if (at + mask / 4 > words.size())
					break;
				blocks[offset] = { &words[at], mask };
				at += mask / 4;
				if (offset == atirage_capture::IMAGE)
				{
					std::memcpy(device->m_regs0, blocks[atirage_capture::REGS0].first, sizeof(device->m_regs0));
					std::memcpy(device->m_regs1, blocks[atirage_capture::REGS1].first, sizeof(device->m_regs1));
					std::memcpy(device->m_dac_colors, blocks[atirage_capture::PALETTE].first, sizeof(device->m_dac_colors));
					u32 const *const misc = blocks[atirage_capture::MISC].first;
					device->m_dac_mask = misc[0];
					g_config.value = exact ? 0 : (misc[1] & 1);
					device->m_renderer->m_trail_x = misc[2];
					for (int k = 0; k < 3; k++)
						device->m_renderer->m_carry[k] = s32(misc[3 + k]);
					device->m_dac_windex = misc[7];
					device->m_dac_rindex = misc[8];
					device->m_dac_state = misc[9];
					std::copy_n(&misc[16], 16, device->m_pll_regs);
					std::memcpy(g_vram.data(), blocks[offset].first, std::min<size_t>(mask, g_vram.size()));
					device->m_renderer->palette_changed();
					for (size_t i = 0; i < watches.size(); i++)
						seen[i] = watched(i);
				}
				break;
		}
		if (!watches.empty() && kind != atirage_capture::BLOCK)
		{
			device->sync_3d("watch");
			for (size_t i = 0; i < watches.size(); i++)
			{
				u64 const now = watched(i);
				if (now != seen[i])
					std::printf("watch %x record %zu frame %u %llx %llx\n", watches[i].first, n, frame, (unsigned long long)seen[i], (unsigned long long)now);
				seen[i] = now;
			}
		}
	}
	device->sync_3d("end");
	if (list)
		std::fclose(list);
	std::printf("records %zu writes %zu frames %u\n", n, writes, frame);
	if (out)
	{
		std::FILE *const f = std::fopen(out, "wb");
		if (!f || std::fwrite(g_vram.data(), 1, g_vram.size(), f) != g_vram.size())
			return 1;
		std::fclose(f);
	}
	if (registers_out)
	{
		std::FILE *const f = std::fopen(registers_out, "wb");
		if (!f || std::fwrite(device->m_regs0, 4, 256, f) != 256 || std::fwrite(device->m_dac_colors, 4, 256, f) != 256)
			return 1;
		std::fclose(f);
	}
	if (!compare)
		return 0;

	u32 const end = atirage_capture::AT_END;
	if (!blocks.count(end + atirage_capture::IMAGE))
	{
		std::printf("no end state: the capture is cut off\n");
		return 3;
	}
	u8 const *const image = reinterpret_cast<u8 const *>(blocks[end + atirage_capture::IMAGE].first);
	size_t wrong = 0, first = 0;
	for (size_t i = 0; i < g_vram.size(); i++)
		if (g_vram[i] != image[i] && !wrong++)
			first = i;
	std::printf("vram_wrong %zu first %zx\n", wrong, first);
	// not the interrupt status and the pins, which change by themselves
	int registers = 0;
	for (u32 i = 0; i < 256; i++)
		if (i != CRTC_INT_CNTL && i != GP_IO && device->m_regs0[i] != blocks[end].first[i])
			std::printf("register %03x %08x captured %08x\n", i * 4, device->m_regs0[i], blocks[end].first[i]), registers++;
	int palette = 0;
	for (u32 i = 0; i < 256; i++)
		palette += device->m_dac_colors[i] != blocks[end + atirage_capture::PALETTE].first[i];
	u32 const *const misc = blocks[end + atirage_capture::MISC].first;
	bool const carry_same = std::equal(device->m_renderer->m_carry.begin(), device->m_renderer->m_carry.end(), &misc[3],
			[] (s32 a, u32 b) { return u32(a) == b; });
	std::printf("registers_wrong %d palette_wrong %d carry %s\n", registers, palette, carry_same ? "same" : "differs");
	return (wrong || registers || palette || !carry_same) ? 3 : 0;
}

static int make(int argc, char **argv)
{
	std::vector<u32> const words = load(argv[2]);
	g_vram.assign(6 << 20, 0);
	std::unique_ptr<atirage_device> const device = make_device(std::atoi(argv[3]) ? 0x4756 : 0x4755);
	device->regs_0_write(DP_MIX, 0x00070007, ~u32(0));
	device->regs_0_write(DAC_CNTL, 0xd00, ~u32(0));
	device->vblank_w(1);
	// some way in, so that the first state isn't empty
	size_t const start = words.size() / 6 * 2, frame = std::max<size_t>(words.size() / 10 * 2, 2);
	for (size_t i = 0; i + 2 <= words.size(); i += 2)
	{
		if (i >= start && !device->m_capture)
			g_config.value = 2;
		if (i % frame == 0 || (i >= start && !device->m_capture))
			device->vblank_w(1);
		if (words[i] >> 31)
			device->framebuffer_w((words[i] & 0x7fffffff) >> 2, words[i + 1] << 8 * (words[i] & 3), u32(0xff) << 8 * (words[i] & 3));
		else
			device->regs_0_write((words[i] & 0x3fc) >> 2, words[i + 1], ~u32(0));
		g_machine.now.s += 1e-6;
	}
	g_config.value = 0;
	device->vblank_w(1);
	return 0;
}

int main(int argc, char **argv)
{
	if (argc >= 3 && !std::strcmp(argv[1], "play"))
		return play(argc, argv);
	if (argc == 4 && !std::strcmp(argv[1], "make"))
		return make(argc, argv);
	return 2;
}
