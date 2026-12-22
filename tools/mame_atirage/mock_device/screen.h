#pragma once
struct screen_device
{
	bool vblank() const { return false; }
	template <typename... A> void configure(A &&...) {}
	template <typename... A> void set_raw(A &&...) {}
	template <typename... A> void set_screen_update(A &&...) {}
	callback<int> screen_vblank() { return callback<int>(); }
};
inline screen_device &SCREEN(machine_config &, char const *) { static screen_device s; return s; }
