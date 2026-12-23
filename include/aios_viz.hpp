// 把 C++ 算法的结果推到 aios 屏幕的「算法」页。单头文件，无依赖，C++11。
//
//   aios::Viz v("PID 调参");
//   v.plot("误差", {{"kp", e1}, {"ki", e2}});
//   v.value("帧率", 28.4, "fps");
//   v.path("轨迹", x, y);
//   v.image("检测", gray, w, h, 1);            // 每像素 1 或 3 字节（RGB），最大 320x240
//
// 用 Unix 数据报发送，从不阻塞；屏幕没开时返回 false，不影响算法。
#pragma once
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <utility>
#include <vector>

namespace aios {

struct Box { double x0, y0, x1, y1; std::string label; };

class Viz {
 public:
  typedef std::vector<std::pair<std::string, double>> Series;

  explicit Viz(const std::string& app, const char* sock = nullptr) : app_(app) {
    const char* env = std::getenv("AIOS_VIZ_SOCK");
    std::memset(&addr_, 0, sizeof addr_);
    addr_.sun_family = AF_UNIX;
    std::snprintf(addr_.sun_path, sizeof addr_.sun_path, "%s",
                  sock ? sock : env ? env : "/run/aios/viz.sock");
    fd_ = ::socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    int size = 1 << 19;
    ::setsockopt(fd_, SOL_SOCKET, SO_SNDBUF, &size, sizeof size);
  }
  ~Viz() { if (fd_ >= 0) ::close(fd_); }
  Viz(const Viz&) = delete;
  Viz& operator=(const Viz&) = delete;

  bool plot(const std::string& key, const Series& v) { return send("plot", key, ",\"v\":" + object(v)); }
  bool bars(const std::string& key, const Series& v) { return send("bars", key, ",\"v\":" + object(v)); }
  bool value(const std::string& key, double v, const std::string& unit = "") {
    return send("value", key, ",\"v\":" + num(v) + ",\"u\":" + quote(unit));
  }
  bool path(const std::string& key, double x, double y) {
    return send("path", key, ",\"v\":[" + num(x) + "," + num(y) + "]");
  }
  bool text(const std::string& key, const std::string& s) { return send("text", key, ",\"v\":" + quote(s)); }
  bool image(const std::string& key, const uint8_t* data, int w, int h, int channels,
             const std::vector<Box>& boxes = std::vector<Box>()) {
    std::string b = ",\"w\":" + std::to_string(w) + ",\"h\":" + std::to_string(h) +
                    ",\"c\":" + std::to_string(channels) + ",\"boxes\":[";
    for (size_t i = 0; i < boxes.size(); ++i)
      b += (i ? ",[" : "[") + num(boxes[i].x0) + "," + num(boxes[i].y0) + "," + num(boxes[i].x1) + "," +
           num(boxes[i].y1) + "," + quote(boxes[i].label) + "]";
    return send("image", key, b + "]", data, size_t(w) * h * channels);
  }
  bool clear() { return send("clear", "", ""); }

 private:
  static std::string num(double v) {
    if (!std::isfinite(v)) return "null";      // 接收端会丢弃这个包
    char s[32];
    std::snprintf(s, sizeof s, "%.9g", v);
    return s;
  }
  static std::string quote(const std::string& s) {
    std::string o = "\"";
    for (unsigned char c : s) {
      if (c == '"' || c == '\\') { o += '\\'; o += char(c); }
      else if (c < 0x20) { char u[8]; std::snprintf(u, sizeof u, "\\u%04x", c); o += u; }
      else o += char(c);
    }
    return o + "\"";
  }
  static std::string object(const Series& v) {
    std::string o = "{";
    for (size_t i = 0; i < v.size(); ++i) o += (i ? "," : "") + quote(v[i].first) + ":" + num(v[i].second);
    return o + "}";
  }
  bool send(const char* kind, const std::string& key, const std::string& body,
            const uint8_t* data = nullptr, size_t n = 0) {
    std::string m = "{\"app\":" + quote(app_) + ",\"t\":\"" + kind + "\",\"k\":" + quote(key) + body + "}\n";
    if (n) m.append(reinterpret_cast<const char*>(data), n);
    return ::sendto(fd_, m.data(), m.size(), 0, reinterpret_cast<sockaddr*>(&addr_), sizeof addr_) ==
           ssize_t(m.size());
  }
  std::string app_;
  sockaddr_un addr_;
  int fd_;
};

}  // namespace aios
