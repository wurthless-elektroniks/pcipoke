-- pcipoke stream replayer for MAME (engine probe plan, step 0b).
--
-- Replays a recording made with ./pcipoke-test --record (stream.txt and
-- stream.bin, see client/pcipoke/stream.py) against MAME's emulation of the
-- same PCI card, and writes what MAME returned for every read, so that
-- tools/compare.py can diff it against the real card.
--
--   export PCIPOKE_STREAM=/path/to/results/RUN/stream.txt \
--   mame pwrmacg3bw -autoboot_script /path/to/pcipoke/tools/mame/pcipoke_replay.lua -autoboot_delay 30 ...
--
-- Environment:
--   PCIPOKE_STREAM        stream.txt to replay (required); stream.bin next to it
--   PCIPOKE_OUT           directory for mame.txt/mame.bin (default: the stream's)
--   PCIPOKE_SKIP          section kinds not to replay, comma separated
--                         (default "boot": the rig's boot hooks bring a card up
--                         from power-on, which MAME's firmware has already done)
--   PCIPOKE_HOST_BRIDGE   tag of the PCI host bridge (default ":pci:00.0", the
--                         Grackle on pwrmacg3bw and the other Gossamer boards)
--   PCIPOKE_KEEP_RUNNING  set to anything to leave MAME running afterwards
--
-- How it works: the whole replay runs inside the autoboot callback, so no
-- emulated time passes and the guest (Open Firmware, wherever autoboot_delay
-- left it) can't touch the card in the middle. Accesses go through the host
-- bridge's own PCI spaces ("memory_space", "io_space", "configuration_space"),
-- which are little-endian, so there's no PowerPC byte swapping in the way.
-- Devices are matched to the rig's by vendor and device ID; their BARs are
-- read from MAME's configuration space.
--
-- Not replayed: delays (no emulated time passes; fine while MAME's engines
-- finish everything at once), reboots, and accesses outside any device's BARs
-- (the rig's DMA region). Polls read once. Writes that the rig's code computed
-- from a read (read-modify-write) are replayed with the rig's values.
--
-- Output, one line per stream line that reads something:
--   LINE VALUE            r, i, cr: what MAME returned (hex)
--   LINE VALUE OK         p: the value read once, and whether it met the condition
--   LINE b BINOFF LENGTH  br: MAME's bytes in mame.bin
--   LINE skip REASON      not replayed
-- plus "#" comment lines with the device mapping and a summary.

local function getenv(name, default)
	local v = os.getenv(name)
	if v == nil or v == "" then return default end
	return v
end

local stream_path = getenv("PCIPOKE_STREAM")
local keep_running = getenv("PCIPOKE_KEEP_RUNNING") ~= nil

local function finish()
	if not keep_running then
		manager.machine:exit()
	end
end

local function split(line)
	local t = {}
	for tok in line:gmatch("%S+") do t[#t + 1] = tok end
	return t
end

local function hex(s)
	if s == nil or s == "-" then return nil end
	return tonumber(s, 16)
end

local function replay()
	if stream_path == nil then
		error("PCIPOKE_STREAM isn't set")
	end
	local dir = stream_path:match("^(.*)[/\\][^/\\]*$") or "."
	local out_dir = getenv("PCIPOKE_OUT", dir)
	local skip = {}
	for kind in getenv("PCIPOKE_SKIP", "boot"):gmatch("[^,%s]+") do skip[kind] = true end

	local host_tag = getenv("PCIPOKE_HOST_BRIDGE", ":pci:00.0")
	local host = manager.machine.devices[host_tag]
	if host == nil then error("no device " .. host_tag .. " (set PCIPOKE_HOST_BRIDGE)") end
	local spaces = host.spaces
	local cfg, mem, iosp = spaces["configuration_space"], spaces["memory_space"], spaces["io_space"]
	if cfg == nil or mem == nil or iosp == nil then
		error(host_tag .. " lacks configuration_space/memory_space/io_space")
	end

	local bin_in = assert(io.open(dir .. "/stream.bin", "rb"))
	local txt_out = assert(io.open(out_dir .. "/mame.txt", "w"))
	local bin_out = assert(io.open(out_dir .. "/mame.bin", "wb"))
	local bin_out_size = 0
	local function out(...)
		txt_out:write(table.concat({ ... }, " "), "\n")
	end

	out("# pcipoke replay in MAME " .. emu.app_version() .. ", system " .. manager.machine.system.name
		.. ", emulated time " .. string.format("%.6f", emu.time()))

	-- MAME's bus 0 devices by ID
	local mame_devs = {}
	for devfn = 0, 255 do
		local id = cfg:read_u32(devfn << 12)
		if id ~= 0 and id ~= 0xffffffff then
			local key = string.format("%04x:%04x", id & 0xffff, id >> 16)
			if mame_devs[key] == nil then mame_devs[key] = devfn end
		end
	end

	local rig_devs = {}      -- bdf -> "vvvv:dddd"
	local mapped = {}        -- bdf -> devfn or false
	local bases = {}         -- bdf -> {bar index -> base} (cleared on config writes)

	local function devfn_of(bdf)
		local m = mapped[bdf]
		if m ~= nil then return m end
		local key = rig_devs[bdf]
		local devfn = key and mame_devs[key]
		if devfn == nil then
			out(string.format("# rig device %s (%s) not found on MAME's bus 0", bdf, key or "unknown"))
			mapped[bdf] = false
			return false
		end
		local command = cfg:read_u16((devfn << 12) | 4)
		out(string.format("# rig %s (%s) = MAME %02x.%x, command %04x", bdf, key, devfn >> 3, devfn & 7, command))
		mapped[bdf] = devfn
		return devfn
	end

	local function bar_base(bdf, bar)
		local devfn = devfn_of(bdf)
		if not devfn then return nil end
		bases[bdf] = bases[bdf] or {}
		local b = bases[bdf][bar]
		if b == nil then
			local reg = (bar == 6) and 0x30 or (0x10 + 4 * bar)
			local v = cfg:read_u32((devfn << 12) | reg)
			if bar == 6 then b = v & 0xfffff800
			elseif (v & 1) == 1 then b = v & 0xfffffffc
			else b = v & 0xfffffff0 end
			out(string.format("# rig %s BAR%d at MAME %08x", bdf, bar, b))
			bases[bdf][bar] = b
		end
		if b == 0 then return nil end
		return b
	end

	local readers = {
		[1] = function(sp, a) return sp:read_u8(a) end,
		[2] = function(sp, a) return sp:read_u16(a) end,
		[4] = function(sp, a) return sp:read_u32(a) end,
	}
	local writers = {
		[1] = function(sp, a, v) sp:write_u8(a, v) end,
		[2] = function(sp, a, v) sp:write_u16(a, v) end,
		[4] = function(sp, a, v) sp:write_u32(a, v) end,
	}
	local unpack_fmt = { [1] = "<I1", [2] = "<I2", [4] = "<I4" }

	local counts = { replayed = 0, reads = 0, skipped = 0, sections_skipped = 0 }
	local section_skipped = false
	local n = 0

	for line in io.lines(stream_path) do
		n = n + 1
		local t = split(line)
		local kind = t[1]
		local refused = t[#t] and t[#t]:sub(1, 1) == "!"

		if kind == "dev" then
			rig_devs[t[2]] = t[3] .. ":" .. t[4]
		elseif kind == "sec" then
			section_skipped = skip[t[2]] == true
			if section_skipped then counts.sections_skipped = counts.sections_skipped + 1 end
		elseif kind == "w" or kind == "r" or kind == "o" or kind == "i" or kind == "p"
				or kind == "bw" or kind == "br" or kind == "cw" or kind == "cr" or kind == "d" or kind == "reboot" then
			local reads = (kind == "r" or kind == "i" or kind == "p" or kind == "br" or kind == "cr")
			local function skipped(reason)
				counts.skipped = counts.skipped + 1
				if reads then out(n, "skip", reason) end
			end

			if section_skipped then
				skipped("section")
			elseif kind == "d" then
				skipped("delay")
			elseif kind == "reboot" then
				skipped("reboot")
			elseif kind == "cw" or kind == "cr" then
				local devfn = devfn_of(t[2])
				if not devfn then
					skipped("no-device")
				else
					local addr = (devfn << 12) | hex(t[3])
					local width = hex(t[4])
					if kind == "cw" then
						writers[width](cfg, addr, hex(t[5]))
						bases[t[2]] = nil
					else
						out(n, string.format("%x", readers[width](cfg, addr)))
					end
					counts.replayed = counts.replayed + 1
				end
			else
				-- memory or I/O: BDF BAR OFF WIDTH ...
				local bdf, bar, off, width = t[2], hex(t[3]), hex(t[4]), hex(t[5])
				local base = (bdf ~= "-") and bar_base(bdf, bar) or nil
				if base == nil then
					skipped(bdf == "-" and "unmapped" or "no-bar")
				else
					local sp = (kind == "o" or kind == "i") and iosp or mem
					local addr = base + off
					if kind == "w" or kind == "o" then
						writers[width](sp, addr, hex(t[6]))
					elseif kind == "r" or kind == "i" then
						out(n, string.format("%x", readers[width](sp, addr)))
					elseif kind == "p" then
						local mask, expect = hex(t[6]), hex(t[7])
						local v = readers[width](sp, addr)
						out(n, string.format("%x", v), ((v & mask) == expect) and 1 or 0)
					elseif kind == "bw" then
						local length, binoff = hex(t[6]), hex(t[7])
						bin_in:seek("set", binoff)
						local data = bin_in:read(length) or ""
						local fmt, write = unpack_fmt[width], writers[width]
						for pos = 1, #data - width + 1, width do
							write(sp, addr + pos - 1, (string.unpack(fmt, data, pos)))
						end
					elseif kind == "br" then
						local row_bytes, pitch, rows = hex(t[6]), hex(t[7]), hex(t[8])
						local start = bin_out_size
						for row = 0, rows - 1 do
							local a = addr + row * pitch
							local data
							if row_bytes <= width then
								data = string.pack(unpack_fmt[width], readers[width](sp, a)):sub(1, row_bytes)
							else
								data = sp:read_range(a, a + row_bytes - 1, width * 8, width)
							end
							bin_out:write(data)
							bin_out_size = bin_out_size + #data
						end
						out(n, "b", string.format("%x", start), string.format("%x", bin_out_size - start))
					end
					counts.replayed = counts.replayed + 1
				end
			end
			if reads and not section_skipped then counts.reads = counts.reads + 1 end
		end
	end

	out(string.format("# done: %d replayed, %d reads, %d skipped, %d sections skipped",
		counts.replayed, counts.reads, counts.skipped, counts.sections_skipped))
	bin_in:close()
	txt_out:close()
	bin_out:close()
	print(string.format("pcipoke replay: %d replayed, %d reads, %d skipped -> %s/mame.txt",
		counts.replayed, counts.reads, counts.skipped, out_dir))
end

local ok, err = pcall(replay)
if not ok then
	print("pcipoke replay FAILED: " .. tostring(err))
	local f = io.open((getenv("PCIPOKE_OUT") or ((stream_path or ""):match("^(.*)[/\\]") or ".")) .. "/mame.txt", "a")
	if f then
		f:write("# FAILED: " .. tostring(err) .. "\n")
		f:close()
	end
end
finish()
