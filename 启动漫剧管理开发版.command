#!/bin/bash
# macOS 源码开发启动入口；等价于 node desktop-drama-manager/dev.mjs，参数原样传递。
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
if ! command -v node >/dev/null 2>&1; then
  echo "未找到 Node.js 20+。请先安装（brew install node@20），或设置 ZLY_NODE20_DIR 并把其 bin 目录加入 PATH。"
  read -r -p "按回车关闭窗口…" _
  exit 1
fi
node desktop-drama-manager/dev.mjs "$@"
status=$?
if [ "$status" -ne 0 ]; then
  read -r -p "启动失败（退出码 $status），按回车关闭窗口…" _
fi
exit "$status"
