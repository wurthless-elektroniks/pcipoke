// Stand-in for MAME's poly.h with the interface atirage_render uses.  Work is held until wait(), then
// drawn bucket by bucket (32 scanlines a bucket, 16 buckets) in a fixed but scrambled order of buckets,
// each bucket's units in the order they came: as poly.h promises and no more.  A span sent to the wrong
// bucket shows up as wrong output.
#pragma once
#include <array>
#include <deque>
#include <functional>
#include <vector>
constexpr u8 POLY_FLAG_NO_WORK_QUEUE = 0x01;
constexpr u8 POLY_FLAG_NO_CLIPPING = 0x02;
class poly_array_base { public: virtual ~poly_array_base() {} virtual void reset() = 0; };
template <class T, int N> class poly_array : public poly_array_base
{
public:
	u32 count() const { return m_items.size(); }
	T &next(int = 0) { m_items.emplace_back(); return m_items.back(); }
	T &last(int = 0) { return m_items.back(); }
	void reset() override { m_items.clear(); }
private:
	std::deque<T> m_items;
};
template <typename BaseType, class ObjectType, int MaxParams, u8 Flags = 0> class poly_manager
{
public:
	struct extent_t { struct param_t { BaseType start, dpdx; }; int16_t startx, stopx; std::array<param_t, MaxParams> param; void *userdata; };
	struct render_delegate
	{
		std::function<void (int32_t, extent_t const &, ObjectType const &, int)> f;
		template <class C> render_delegate(void (C::*m)(int32_t, extent_t const &, ObjectType const &, int), C *o)
			: f([m, o] (int32_t y, extent_t const &e, ObjectType const &ob, int t) { (o->*m)(y, e, ob, t); }) {}
	};
	poly_manager(running_machine &) { register_poly_array(m_object); }
	virtual ~poly_manager() {}
	poly_array<ObjectType, 1> &object_data() { return m_object; }
	void register_poly_array(poly_array_base &a) { m_arrays.push_back(&a); }
	template <int P> u32 render_extents(rectangle const &, render_delegate const &cb, int start, int n, extent_t const *ext)
	{
		ObjectType const *object = &m_object.last();
		for (int i = 0; i < n; i++)
		{
			int const y = start + i;
			m_buckets[(u32(y) / 32) % 16].push_back(unit{ y, ext[i], cb.f, object });
		}
		m_units += n;
		return n;
	}
	void wait(char const * = "")
	{
		static int const order[16] = { 7, 3, 12, 0, 15, 9, 1, 14, 5, 11, 2, 8, 13, 4, 10, 6 };
		for (int b = 0; b < 16; b++)
		{
			for (auto &u : m_buckets[order[b]])
				u.f(u.y, u.e, *u.object, 0);
			m_buckets[order[b]].clear();
		}
		for (auto *a : m_arrays)
			a->reset();
		m_units = 0;
	}
	u64 units() const { return m_units; }
private:
	struct unit { int y; extent_t e; std::function<void (int32_t, extent_t const &, ObjectType const &, int)> f; ObjectType const *object; };
	poly_array<ObjectType, 1> m_object;
	std::vector<poly_array_base *> m_arrays;
	std::array<std::vector<unit>, 16> m_buckets;
	u64 m_units = 0;
};
