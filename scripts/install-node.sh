#!/usr/bin/env bash
# 在项目目录内安装固定版本的 Node.js（Paperclip 要求 Node >= 24.11）。
# 不修改全局 PATH、Homebrew 或 shell 配置；删除 .runtime/toolchain 即可回滚。
set -euo pipefail

# 不读 NODE_VERSION：官方 node 镜像（Paperclip 的镜像也是）把它设成不带 v 的 24.22.3，下载地址会 404（2026-12-31）
NODE_VERSION="${PAGENTOS_NODE_VERSION:-v24.22.3}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLCHAIN="$ROOT/.runtime/toolchain"

case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) PLATFORM="darwin-arm64" ;;
  Darwin-x86_64) PLATFORM="darwin-x64" ;;
  Linux-x86_64) PLATFORM="linux-x64" ;;
  Linux-aarch64) PLATFORM="linux-arm64" ;;
  *) echo "unsupported platform: $(uname -s)-$(uname -m)" >&2; exit 1 ;;
esac

# Node.js 18 起官方 Linux 二进制要求 glibc >= 2.28；更旧的系统（例如 CentOS 7 的 2.17）装上也无法运行
if [ "$(uname -s)" = Linux ]; then
  GLIBC="$(getconf GNU_LIBC_VERSION 2>/dev/null | awk '{print $2}')"
  if [ -n "$GLIBC" ] && [ "$(printf '%s\n2.28\n' "$GLIBC" | sort -V | head -n 1)" != "2.28" ]; then
    echo "glibc $GLIBC is older than 2.28: the official Node.js $NODE_VERSION binary cannot run on this machine." >&2
    echo "Run Paperclip in Docker instead (docs/deployment.md)." >&2
    exit 1
  fi
fi

NAME="node-${NODE_VERSION}-${PLATFORM}"
TARGET="$TOOLCHAIN/$NAME"
if [ -x "$TARGET/bin/node" ]; then
  echo "node already installed: $("$TARGET/bin/node" --version) at $TARGET"
  ln -sfn "$NAME" "$TOOLCHAIN/node"
  exit 0
fi

mkdir -p "$TOOLCHAIN"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

BASE="https://nodejs.org/dist/${NODE_VERSION}"
curl -fsSL --retry 3 -o "$TMP/SHASUMS256.txt" "$BASE/SHASUMS256.txt"
curl -fsSL --retry 3 -o "$TMP/$NAME.tar.gz" "$BASE/$NAME.tar.gz"

EXPECTED="$(grep " $NAME.tar.gz\$" "$TMP/SHASUMS256.txt" | awk '{print $1}')"
if command -v sha256sum >/dev/null; then
  ACTUAL="$(sha256sum "$TMP/$NAME.tar.gz" | awk '{print $1}')"
else
  ACTUAL="$(shasum -a 256 "$TMP/$NAME.tar.gz" | awk '{print $1}')"
fi
if [ -z "$EXPECTED" ] || [ "$EXPECTED" != "$ACTUAL" ]; then
  echo "sha256 mismatch for $NAME.tar.gz (expected=$EXPECTED actual=$ACTUAL)" >&2
  exit 1
fi

tar -xzf "$TMP/$NAME.tar.gz" -C "$TOOLCHAIN"
ln -sfn "$NAME" "$TOOLCHAIN/node"
echo "installed $("$TARGET/bin/node" --version) at $TARGET (sha256 $ACTUAL)"
