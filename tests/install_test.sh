#!/bin/bash
# 在容器里演练 install.sh：把 systemctl、uname 等换成假的，检查文件、config.txt 和卸载还原。
# 用法：docker run --rm -v <仓库>:/p:ro aios-test:full bash /p/tests/install_test.sh
set -euo pipefail
W=$(mktemp -d); cp -r /p "$W/src"; cd "$W/src"
mkdir -p "$W/bin" /boot/overlays /lib/firmware /etc/X11/xorg.conf.d /etc/udev/rules.d /lib/modules/6.1.83 /opt/aios
ln -sfn /venv /opt/aios/venv
for c in systemctl depmod apt-get; do printf '#!/bin/sh\nexit 0\n' > "$W/bin/$c"; done
# shellcheck disable=SC2016  # $1 要留给假的 uname 自己展开
printf '#!/bin/sh\n[ "$1" = -m ] && echo aarch64 || echo 6.1.83\n' > "$W/bin/uname"
printf '#!/bin/sh\necho /devices/platform/spi_master/spi1/spi1.1/drm/card0\n' > "$W/bin/udevadm"
chmod +x "$W"/bin/*; export PATH="$W/bin:$PATH"
printf 'D-Robotics RDK X5 V1.0\0' > "$W/model"
sed -i "s#/proc/device-tree/model#$W/model#g; s#/sys/class/graphics/fb\*/name#$W/fbname#g" install.sh
ok() { echo "ok   $1"; }
has() { grep -qxF "$1" /boot/config.txt; }

ORIG=$'# 用户自己的注释\ndtoverlay=dtoverlay_imu_bmi088_i2c5_x5_rdk\ndtparam=uart3=on\nion=ion_cma_size=0x20000000'
printf '%s' "$ORIG" > /boot/config.txt      # 故意不带结尾换行
cp /boot/config.txt "$W/orig"

./install.sh >/dev/null; cmp /boot/config.txt "$W/orig"; ok "基础安装不碰启动配置"
[ "$(stat -c %a:%G /etc/aios/aios.env)" = 640:aios ]; ok "密钥文件只有 aios 组能读"
aios --version >/dev/null; ok "命令行能启动"
echo 'ANTHROPIC_API_KEY=keep' >> /etc/aios/aios.env
./install.sh >/dev/null; grep -q '^ANTHROPIC_API_KEY=keep' /etc/aios/aios.env; ok "重复安装保留密钥"

printf 'Section "Device"\n    Option     "kmsdev" "/dev/dri/card0"\nEndSection\n' > /etc/X11/xorg.conf.d/99-spi-lcd.conf
printf 'Section "InputClass"\nEndSection\n' > /etc/X11/xorg.conf.d/90-touch.conf
echo old > /lib/firmware/st7796s.bin
./install.sh --screen --imu >/dev/null; ./install.sh --screen --imu >/dev/null
has dtoverlay=aios-lcd35f && has dtoverlay=aios-bmi088-i2c && has ion=ion_cma_size=0x20000000
[ "$(grep -c aios- /boot/config.txt)" = 2 ]; has '#aios# dtoverlay=dtoverlay_imu_bmi088_i2c5_x5_rdk'; ok "加屏和 IMU，重复执行不会写重复行"
[ -e /lib/modules/6.1.83/updates/aios/aios_bmi088.ko ] && [ -e /etc/udev/rules.d/71-aios-imu.rules ]; ok "IMU 驱动和权限规则装好"
cmp firmware/st7796s.bin /lib/firmware/st7796s.bin; ls /lib/firmware/st7796s.bin.aios-* >/dev/null; ok "旧固件有备份"
[ -e /etc/X11/xorg.conf.d/99-spi-lcd.conf.aios-off ] && [ -e /etc/X11/xorg.conf.d/90-touch.conf ]; ok "只停用占屏的桌面配置"

./install.sh --uninstall >/dev/null
diff <(cat "$W/orig"; echo) /boot/config.txt; [ -e /etc/X11/xorg.conf.d/99-spi-lcd.conf ]; ok "卸载后启动配置和桌面配置还原"
[ ! -e /lib/modules/6.1.83/updates/aios ] && ! ls /etc/udev/rules.d/*aios* >/dev/null 2>&1; ok "卸载后驱动和规则都删掉"

rm -rf /lib/modules/6.1.83/updates; echo panel-mipi-dbid > "$W/fbname"; echo mine > /lib/firmware/st7796s.bin
./install.sh --screen --flip >/dev/null
[ ! -e /lib/modules/6.1.83/updates ] && [ "$(cat /lib/firmware/st7796s.bin)" = mine ] && ! has dtoverlay=aios-lcd35f
grep -qx AIOS_FLIP=1 /etc/aios/aios.env; ok "屏已能用时沿用现有驱动，只记下倒装"
echo "全部通过"
