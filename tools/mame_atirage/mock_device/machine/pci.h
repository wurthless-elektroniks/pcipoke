#pragma once
class pci_device : public device_t
{
public:
	enum { M_MEM = 1, M_IO = 2, M_PREF = 4 };
	template <typename... A> pci_device(A &&...) {}
	virtual ~pci_device() {}
	virtual void device_start() {}
	virtual void device_reset() {}
	virtual void device_stop() {}
	virtual void device_add_mconfig(machine_config &) {}
	virtual ioport_constructor device_input_ports() const { return nullptr; }
	virtual const tiny_rom_entry *device_rom_region() const { return nullptr; }
	virtual void config_map(address_map &) {}
	virtual void map_extra(uint64_t, uint64_t, uint64_t, address_space *, uint64_t, uint64_t, uint64_t, address_space *) {}
	template <typename... A> void add_map(A &&...) {}
	template <typename... A> void add_rom(A &&...) {}
	template <typename... A> void set_ids(A &&...) {}
	template <typename... A> void set_map_address(A &&...) {}
	void remap_cb() {}
	u32 clock() const { return 14318181; }
	char const *tag() const { return "atirage"; }
	running_machine &machine() const { static running_machine m; return m; }
	u16 command = 0;
	u8 intr_pin = 0, intr_line = 0, revision = 0;
	u32 expansion_rom_base = 0;
};
