// Stand-in for MAME's emu.h: only what atirage_render.cpp uses
#pragma once
#include <cstddef>
#include <cstdint>
#include <type_traits>
using u8 = uint8_t; using u16 = uint16_t; using u32 = uint32_t; using u64 = uint64_t;
using s8 = int8_t; using s16 = int16_t; using s32 = int32_t; using s64 = int64_t;
#define ATTR_COLD
#define NAME(x) x, #x
template <typename T, typename U> constexpr T BIT(T x, U n) noexcept { return (x >> n) & T(1); }
template <typename T, typename U, typename V> constexpr T BIT(T x, U n, V w) { return (x >> n) & T((std::make_unsigned_t<T>(1) << w) - 1); }
namespace util {
template <typename T, typename U> constexpr std::make_signed_t<T> sext(T value, U width) noexcept
{ return std::make_signed_t<T>(value << (8 * sizeof(T) - width)) >> (8 * sizeof(T) - width); }
template <typename T, typename U> constexpr T make_bitmask(U n) { return T((std::make_unsigned_t<T>(1) << n) - 1); }
}
class running_machine {};
class device_t { public: template <typename T> void save_item(T &, const char *, int = 0) {} };
struct rectangle { int l, r, t, b; constexpr rectangle(int a, int b_, int c, int d) : l(a), r(b_), t(c), b(d) {} };
