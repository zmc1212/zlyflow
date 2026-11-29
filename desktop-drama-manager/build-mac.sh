#!/bin/bash
# 构建「ZLY 漫剧管理」macOS 应用与 DMG。
# 依赖：Node 20+、pnpm、Rust（rustup）、Xcode Command Line Tools、Python 3.10+、FFmpeg。
# 用法：./build-mac.sh [--python /path/to/python3] [--ffmpeg-dir /path/to/bin] [--target-dir /path/to/target] [--skip-frontend]
set -euo pipefail

desktop="$(cd "$(dirname "$0")" && pwd)"
root="$(dirname "$desktop")"
python_bin="${PYTHON:-python3}"
ffmpeg_dir="${FFMPEG_DIR:-}"
skip_frontend=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --python) python_bin="${2:?--python 缺少路径}"; shift 2 ;;
    --ffmpeg-dir) ffmpeg_dir="${2:?--ffmpeg-dir 缺少路径}"; shift 2 ;;
    --target-dir) CARGO_TARGET_DIR="${2:?--target-dir 缺少路径}"; shift 2 ;;
    --skip-frontend) skip_frontend=1; shift ;;
    -h|--help) sed -n '2,5p' "$0"; exit 0 ;;
    *) echo "无法识别的参数：$1" >&2; exit 2 ;;
  esac
done

export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$desktop/tmp/target-build}"
target_root="$CARGO_TARGET_DIR"

step() { printf '\n==> %s\n' "$1"; }
fail() { printf '构建失败：%s\n' "$1" >&2; exit 1; }
remove_build_tree() {
  case "$1" in
    "$desktop"/*) rm -rf "$1" ;;
    *) fail "拒绝清理应用构建目录以外的路径：$1" ;;
  esac
}

step "检查构建环境"
command -v node >/dev/null 2>&1 || fail "未找到 Node.js。请安装 Node 20+。"
node_version="$(node -v)"
node_major="${node_version#v}"
node_major="${node_major%%.*}"
[ "$node_major" -ge 20 ] || fail "需要 Node 20+（当前 $node_version）。"
command -v pnpm >/dev/null 2>&1 || fail "未找到 pnpm。"
command -v rustc >/dev/null 2>&1 || fail "未找到 Rust 工具链；请安装 rustup 并执行 xcode-select --install。"
host="$(rustc -vV | sed -n 's/^host: //p')"
echo "Node $node_version / pnpm $(pnpm -v) / $(rustc -V) / target $host / CARGO_TARGET_DIR $CARGO_TARGET_DIR"

[ -d "$root/frontend/node_modules" ] || fail "缺少 frontend/node_modules，请先执行 pnpm --dir frontend install。"
[ -d "$desktop/node_modules" ] || fail "缺少 desktop-drama-manager/node_modules，请在该目录执行 npm ci。"

if [ "$skip_frontend" -eq 0 ]; then
  step "构建独立前端"
  (cd "$root" && pnpm --dir frontend build:drama)
fi
[ -f "$root/frontend/drama-dist/index.html" ] || fail "缺少 frontend/drama-dist/index.html。"

step "准备 Python 构建环境（.venv-build）"
venv="$desktop/.venv-build"
venv_python="$venv/bin/python"
if [ ! -x "$venv_python" ]; then
  "$python_bin" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 10) else 1)' \
    || fail "需要 Python 3.10+（当前 $("$python_bin" -V 2>&1)）。"
  "$python_bin" -m venv "$venv"
  "$venv_python" -m pip install --upgrade pip
  "$venv_python" -m pip install -r "$root/backend/requirements.txt" "pyinstaller==6.22.3"
else
  "$venv_python" -c 'import PyInstaller' 2>/dev/null || "$venv_python" -m pip install "pyinstaller==6.22.3"
fi

step "构建本机后端 sidecar（PyInstaller onedir）"
remove_build_tree "$desktop/dist/zly-drama-backend"
(cd "$desktop" && "$venv_python" -m PyInstaller --noconfirm --clean \
  --distpath "$desktop/dist" --workpath "$desktop/build" "$desktop/backend.spec")

step "同步 sidecar 到 Tauri 资源目录"
remove_build_tree "$desktop/src-tauri/resources/backend"
cp -R "$desktop/dist/zly-drama-backend" "$desktop/src-tauri/resources/backend"
[ -x "$desktop/src-tauri/resources/backend/zly-drama-backend" ] || fail "sidecar 可执行文件未生成。"
[ -f "$desktop/src-tauri/resources/backend/_internal/web/index.html" ] || fail "sidecar 未包含前端静态文件（_internal/web）。"
if command -v codesign >/dev/null 2>&1; then
  # Apple Silicon 要求可执行文件至少有 ad-hoc 签名，否则启动即被系统终止。
  codesign --force --sign - "$desktop/src-tauri/resources/backend/zly-drama-backend" \
    || fail "sidecar ad-hoc 签名失败。"
fi

step "检查内置 FFmpeg"
ffmpeg_res="$desktop/src-tauri/resources/ffmpeg"
mkdir -p "$ffmpeg_res"
if [ -n "$ffmpeg_dir" ]; then
  for name in ffmpeg ffprobe; do
    [ -f "$ffmpeg_dir/$name" ] || fail "FFMPEG_DIR 中缺少 $name。"
    cp -f "$ffmpeg_dir/$name" "$ffmpeg_res/$name"
  done
  if [ -f "$ffmpeg_dir/LICENSE.txt" ]; then cp -f "$ffmpeg_dir/LICENSE.txt" "$ffmpeg_res/LICENSE.txt"; fi
fi
for name in ffmpeg ffprobe; do
  if [ ! -f "$ffmpeg_res/$name" ]; then
    bundled_source="$(command -v "$name" 2>/dev/null || true)"
    [ -n "$bundled_source" ] || fail "缺少 $name。请执行 brew install ffmpeg，或用 --ffmpeg-dir/FFMPEG_DIR 指定包含 ffmpeg、ffprobe 的目录。"
    cp -f "$bundled_source" "$ffmpeg_res/$name"
  fi
done
if [ ! -f "$ffmpeg_res/LICENSE.txt" ]; then
  printf 'FFmpeg binaries copied from the local FFmpeg installation at build time.\n' > "$ffmpeg_res/LICENSE.txt"
fi

step "构建命令行工具 zly-edit"
mkdir -p "$desktop/src-tauri/binaries"
# 命令行工具与应用同属一个 Cargo 包；首次构建时 externalBin 还未生成，先关闭该资源的打包校验。
(cd "$desktop" && TAURI_CONFIG='{"bundle":{"externalBin":[]}}' \
  cargo build --release --manifest-path src-tauri/Cargo.toml --bin zly-edit)
[ -x "$target_root/release/zly-edit" ] || fail "未生成 zly-edit。"
cp -f "$target_root/release/zly-edit" "$desktop/src-tauri/binaries/zly-edit-$host"
if command -v codesign >/dev/null 2>&1; then
  codesign --force --sign - "$desktop/src-tauri/binaries/zly-edit-$host" || fail "zly-edit ad-hoc 签名失败。"
fi

step "构建 macOS 应用与 DMG"
(cd "$desktop" && npm run build -- --config src-tauri/tauri.mac.conf.json)

dmg="$(ls -t "$target_root/release/bundle/dmg/"*.dmg 2>/dev/null | head -n 1 || true)"
[ -n "$dmg" ] || fail "未找到 DMG 产物。"

step "构建完成"
echo "$dmg"
shasum -a 256 "$dmg"
