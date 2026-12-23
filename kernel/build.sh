#!/bin/bash
# 重新编译随附的内核模块：BMI088 驱动和屏幕用的 4 个（内核不是 6.1.83 时才需要）。在 x86 Ubuntu 22.04 上运行，约需 15GB 空间。
#   sudo apt install build-essential bc bison flex libssl-dev libelf-dev gcc-aarch64-linux-gnu kmod git
#   ./build.sh [提交号或分支]      随附的模块编自 b2edb450
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REF=${1:-b2edb450c6eaef1c7277885d49f74efb6088b634}
SRC=$HERE/src OUT=$HERE/out
export ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu-
if [ ! -d "$SRC/.git" ]; then git init -q "$SRC"; git -C "$SRC" remote add origin https://github.com/D-Robotics/x5-kernel; fi
git -C "$SRC" fetch -q --depth 1 origin "$REF"
git -C "$SRC" checkout -q --detach FETCH_HEAD
make -s -C "$SRC" O="$OUT" hobot_x5_rdk_ubuntu_defconfig
(cd "$SRC" && scripts/kconfig/merge_config.sh -m -O "$OUT" "$OUT/.config" "$HERE/display.config" > /dev/null)
make -s -C "$SRC" O="$OUT" olddefconfig
make -s -C "$SRC" O="$OUT" -j"$(nproc)" Image modules
make -s -C "$SRC" O="$OUT" M="$HERE/drivers" W=1 modules
REL=$(cat "$OUT/include/config/kernel.release")
DEST=$HERE/../modules/$REL
mkdir -p "$DEST"
for m in panel-mipi-dbi drm_mipi_dbi drm_dma_helper gpio_backlight; do
  find "$OUT/drivers" -name "$m.ko" -exec aarch64-linux-gnu-strip --strip-debug -o "$DEST/$m.ko" {} \;
done
aarch64-linux-gnu-strip --strip-debug -o "$DEST/aios_bmi088.ko" "$HERE/drivers/aios_bmi088.ko"
echo "Built $DEST. Also change the hard-coded 6.1.83 in install.sh to $REL"
