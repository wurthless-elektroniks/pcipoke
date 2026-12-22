#pragma once
enum : u32 { OPEN_FLAG_WRITE = 1, OPEN_FLAG_CREATE = 2, OPEN_FLAG_CREATE_PATHS = 4 };
class emu_file
{
public:
	emu_file(char const *, u32) {}
	~emu_file() { if (m_f) std::fclose(m_f); }
	std::error_condition open(std::string const &name)
	{
		m_f = std::fopen(name.c_str(), "wb");
		m_name = name;
		return m_f ? std::error_condition() : std::make_error_condition(std::errc::io_error);
	}
	u32 write(void const *p, u32 n) { return std::fwrite(p, 1, n, m_f); }
	char const *fullpath() const { return m_name.c_str(); }
private:
	std::FILE *m_f = nullptr;
	std::string m_name;
};
inline std::error_condition video_manager::open_next(emu_file &file, char const *, u32)
{
	char const *const name = std::getenv("CAPTURE");
	return file.open(name ? name : "capture.r2cap");
}
