#!/usr/bin/env bash
# 在项目目录内安装固定版本的 Node.js（Paperclip 要求 Node >= 24.11）。
# 不修改全局 PATH、Homebrew 或 shell 配置；删除 .runtime/toolchain 即可回滚。
set -euo pipefail

NODE_VERSION="${NODE_VERSION:-v24.22.3}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOLCHAIN="$ROOT/.runtime/toolchain"

case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) PLATFORM="darwin-arm64" ;;
  Darwin-x86_64) PLATFORM="darwin-x64" ;;
  Linux-x86_64) PLATFORM="linux-x64" ;;
  Linux-aarch64) PLATFORM="linux-arm64" ;;
  *) echo "unsupported platform: $(uname -s)-$(uname -m)" >&2; exit 1 ;;
esac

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
ACTUAL="$(shasum -a 256 "$TMP/$NAME.tar.gz" | awk '{print $1}')"
if [ -z "$EXPECTED" ] || [ "$EXPECTED" != "$ACTUAL" ]; then
  echo "sha256 mismatch for $NAME.tar.gz (expected=$EXPECTED actual=$ACTUAL)" >&2
  exit 1
fi

tar -xzf "$TMP/$NAME.tar.gz" -C "$TOOLCHAIN"
ln -sfn "$NAME" "$TOOLCHAIN/node"
echo "installed $("$TARGET/bin/node" --version) at $TARGET (sha256 $ACTUAL)"
