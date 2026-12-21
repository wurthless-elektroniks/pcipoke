#pragma once
inline u16 get_u16be(u8 const *p) { return (p[0] << 8) | p[1]; }
inline u16 get_u16le(u8 const *p) { return p[0] | (p[1] << 8); }
inline u32 get_u32be(u8 const *p) { return (u32(p[0]) << 24) | (p[1] << 16) | (p[2] << 8) | p[3]; }
inline u32 get_u32le(u8 const *p) { return p[0] | (p[1] << 8) | (p[2] << 16) | (u32(p[3]) << 24); }
inline void put_u16be(u8 *p, u16 v) { p[0] = v >> 8; p[1] = v; }
inline void put_u16le(u8 *p, u16 v) { p[0] = v; p[1] = v >> 8; }
inline void put_u32be(u8 *p, u32 v) { p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v; }
inline void put_u32le(u8 *p, u32 v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }
