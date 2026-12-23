#!/bin/bash
# Install aios on an RDK X5, on top of the official system. No reflashing.
#
#   sudo ./install.sh                 AI, CLI and MCP only (boot configuration untouched, no reboot)
#   sudo ./install.sh --imu           add the BMI088 (jumpers on the I2C side); takes effect after a reboot
#   sudo ./install.sh --screen        add the Waveshare 3.5" screen; takes effect after a reboot. --flip if it is upside down
#   sudo ./install.sh --uninstall     remove everything and the lines it added to config.txt
# 提示跟着系统语言走：中文系统出中文，其他都出英文。pick 后面先写中文再写英文。
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
CFG=/boot/config.txt
IMU=0 SCREEN=0 FLIP=0 REMOVE=0 REBOOT=0
for a in "$@"; do
  case $a in
    --imu) IMU=1 ;; --screen) SCREEN=1 ;; --flip) FLIP=1 ;; --uninstall) REMOVE=1 ;;
    *) sed -n '2,7s/^# \{0,1\}//p' "$0"; exit 1 ;;
  esac
done
pick() { case ${LC_ALL:-${LANG:-}} in zh*) echo "$1" ;; *) echo "$2" ;; esac; }
say() { printf '\033[1m%s\033[0m\n' "$(pick "$@")"; }
die() { pick "错误：$1" "Error: $2" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "请用 sudo 运行" "run this with sudo"

backup() { if [ -e "$1" ]; then cp -a "$1" "$1.aios-$(date +%Y%m%d-%H%M%S)"; fi; }
install_modules() {     # 模块名...
  [ "$(uname -r)" = 6.1.83 ] || die "随附的内核模块只适用于 6.1.83，当前是 $(uname -r)；用 kernel/build.sh 重新编译" \
    "the bundled kernel modules only fit 6.1.83 and this is $(uname -r); rebuild them with kernel/build.sh"
  install -d /lib/modules/6.1.83/updates/aios
  local m
  for m in "$@"; do install -m 644 "$HERE/modules/6.1.83/$m.ko" /lib/modules/6.1.83/updates/aios/; done
  depmod -a
}
enable_overlay() {
  install -m 644 "$HERE/overlay/$1.dtbo" /boot/overlays/
  grep -qxF "dtoverlay=$1" $CFG || { [ -z "$(tail -c1 $CFG)" ] || echo >> $CFG; echo "dtoverlay=$1" >> $CFG; }
  REBOOT=1
}

if [ $REMOVE = 1 ]; then
  systemctl disable --now aiosd aios-hwd aios-exec.socket 2>/dev/null || true
  systemctl stop aios-vision aios-voice aios-llm 2>/dev/null || true
  rm -f /etc/systemd/system/{aiosd,aios-hwd,aios-exec@}.service /etc/systemd/system/aios-exec.socket
  rm -f /usr/local/bin/aios /usr/local/include/aios_viz.hpp /etc/udev/rules.d/7[12]-aios-*.rules
  for f in /etc/X11/xorg.conf.d/*.aios-off; do
    if [ -e "$f" ]; then mv "$f" "${f%.aios-off}"; pick "已恢复 ${f%.aios-off}" "Restored ${f%.aios-off}"; fi
  done
  systemctl daemon-reload
  if grep -qE '^dtoverlay=aios-|^#aios# ' $CFG; then
    backup $CFG
    sed -i '/^dtoverlay=aios-/d; s/^#aios# //' $CFG
    pick "已从 $CFG 移除 aios 的 overlay，重启后生效" "Removed the aios overlays from $CFG; takes effect after a reboot"
  fi
  rm -rf /opt/aios "/lib/modules/$(uname -r)/updates/aios"
  depmod -a
  say "已卸载。配置和数据还在 /etc/aios、/var/lib/aios，用户 aios、aios-cmd 也保留，需要的话自行删除。" \
    "Uninstalled. Settings and data in /etc/aios and /var/lib/aios, and the users aios and aios-cmd, are kept; remove them yourself if you want to."
  exit 0
fi

[ "$(uname -m)" = aarch64 ] || die "只支持 RDK（aarch64）" "this only supports RDK boards (aarch64)"
model=$(tr -d '\0' < /proc/device-tree/model)
grep -qi 'rdk\|d-robotics' <<< "$model" || die "没有认出 RDK 板卡：$model" "this does not look like an RDK board: $model"

say "1/4 依赖" "1/4 Dependencies"
need=()
for p in python3-venv fonts-wqy-microhei i2c-tools; do
  dpkg -s "$p" >/dev/null 2>&1 || need+=("$p")
done
/usr/bin/python3 -c 'import PIL.ImageFont' 2>/dev/null || need+=(python3-pil)      # 也可能是用 pip 装的
/usr/bin/python3 -c 'import numpy' 2>/dev/null || need+=(python3-numpy)
apt_install() { apt-get install -y -q --no-install-recommends "${need[@]}"; }
if [ ${#need[@]} -gt 0 ]; then
  pick "安装 ${need[*]}" "Installing ${need[*]}"
  apt_install || { apt-get update -q && apt_install; }     # 更新软件源要几十 MB，不需要就不做
fi

say "2/4 程序" "2/4 Programs"
getent group aios >/dev/null || groupadd --system aios
getent group graphics >/dev/null || groupadd --system graphics      # RDK OS 把 /dev/fb0 归在这个组
id aios >/dev/null 2>&1 || useradd --system -g aios -d /var/lib/aios -s /usr/sbin/nologin aios
id aios-cmd >/dev/null 2>&1 || useradd --system -U -d /var/lib/aios-cmd -s /usr/sbin/nologin aios-cmd
[ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ] && usermod -aG aios "$SUDO_USER"
mkdir -p /opt/aios /etc/aios
[ -x /opt/aios/venv/bin/python ] || python3 -m venv --system-site-packages /opt/aios/venv
/opt/aios/venv/bin/pip install -q --disable-pip-version-check -r "$HERE/aios/requirements.lock"
site=$(/opt/aios/venv/bin/python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
rm -rf "$site/aios" && cp -r "$HERE/aios/aios" "$site/aios"
/opt/aios/venv/bin/python -m compileall -q "$site/aios"
install -m 644 "$HERE/aios/exec.py" /opt/aios/exec.py
install -m 755 "$HERE/system/aios" /usr/local/bin/aios
install -m 644 "$HERE/include/aios_viz.hpp" /usr/local/include/
[ -e /etc/aios/aios.env ] || install -m 640 -g aios "$HERE/system/aios.env" /etc/aios/aios.env

say "3/4 可选件" "3/4 Optional parts"
if [ $IMU = 1 ] || [ $SCREEN = 1 ]; then
  backup $CFG
  # 官方 BMI088 overlay 会关掉 SPI1，也会抢走传感器；注释掉而不是删除，卸载时恢复
  sed -i -E 's/^(dtoverlay=dtoverlay_imu_bmi088\w*)/#aios# \1/' $CFG
fi
if [ $IMU = 1 ]; then
  install_modules aios_bmi088
  install -m 644 "$HERE/system/71-aios-imu.rules" /etc/udev/rules.d/
  enable_overlay aios-bmi088-i2c
fi
if [ $SCREEN = 1 ]; then
  if grep -qE 'panel-mipi-dbi' /sys/class/graphics/fb*/name 2>/dev/null; then
    pick "屏幕驱动已经在工作，沿用现有驱动和 overlay" "The screen driver already works; keeping it and its overlay"
  else
    install_modules panel-mipi-dbi drm_mipi_dbi drm_dma_helper gpio_backlight
    backup /lib/firmware/st7796s.bin
    install -m 644 "$HERE/firmware/st7796s.bin" /lib/firmware/st7796s.bin
    enable_overlay aios-lcd35f
  fi
  sed -i "s/^AIOS_FLIP=.*/AIOS_FLIP=$FLIP/" /etc/aios/aios.env
  rm -f /var/lib/aios/screen.json              # 以这次安装选的方向为准
  install -m 644 "$HERE/system/72-aios-seat.rules" /etc/udev/rules.d/
  # 有的教程会把桌面写死在 SPI 屏上；留着它桌面会起不来。改名停用，卸载时恢复
  for f in /etc/X11/xorg.conf.d/*.conf; do
    [ -e "$f" ] || continue
    dev=$(sed -n '/^[^#]*"kmsdev"/{s/.*"kmsdev"[^"]*"\([^"]*\)".*/\1/p;q}' "$f")
    if [ -n "$dev" ] && udevadm info -q path -n "$dev" 2>/dev/null | grep -q '/spi_master/'; then
      mv "$f" "$f.aios-off"
      pick "已停用 $f（它让桌面占用这块屏）" "Disabled $f (it gave this screen to the desktop)"
    fi
  done
  REBOOT=1
fi

say "4/4 服务" "4/4 Services"
install -m 644 "$HERE"/system/*.service "$HERE"/system/*.socket /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q aios-hwd aiosd aios-exec.socket
systemctl restart aios-hwd aios-exec.socket aiosd
sleep 2
systemctl --quiet is-active aiosd aios-hwd || die "服务没有起来：journalctl -u aiosd -u aios-hwd -b" "the services did not start: journalctl -u aiosd -u aios-hwd -b"
say "装好了。" "Installed."
pick "  试一下：aios system info" "  Try it: aios system info"
pick "  界面是英文的，换成中文：aios screen language zh" "  For the Chinese interface: aios screen language zh"
pick "  用 AI：把密钥写进 /etc/aios/aios.env，sudo systemctl restart aiosd，再 aios ask \"接了哪些外设？\"" \
  "  For AI: put a key in /etc/aios/aios.env, sudo systemctl restart aiosd, then aios ask \"What devices are connected?\""
[ $REBOOT = 0 ] || pick "  可选件要重启后生效：sudo reboot，之后运行 aios doctor" "  Reboot for the optional parts: sudo reboot, then run aios doctor"
