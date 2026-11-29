#!/bin/bash
# 运行已构建的 macOS 桌面程序；未构建时提示使用 build-mac.sh 或安装 .dmg。
cd "$(dirname "$0")" || exit 1
target="${CARGO_TARGET_DIR:-desktop-drama-manager/tmp/target-build}"
app="$target/release/bundle/macos/ZLY 漫剧管理.app"
binary="$target/release/zly-drama-manager"
if [ -d "$app" ]; then
  open "$app"
  exit 0
fi
if [ -x "$binary" ]; then
  exec "$binary"
fi
echo "尚未构建桌面程序，请先运行 desktop-drama-manager/build-mac.sh，或安装构建好的 .dmg。"
read -r -p "按回车关闭窗口…" _
exit 1
