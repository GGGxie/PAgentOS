#!/usr/bin/env bash
# 从 evals/fixtures/sample-app 生成独立的 MVP 测试仓库（本地 git，无远端），默认放在数据目录的 repos/sample-app，
# 即 paperclip/company.yaml 中项目 sample-app 绑定的仓库。
# 用固定的作者和时间提交，保证初始 commit 可复现；不修改任何 git 全局配置。
#   ./scripts/make-sample-repo.sh            # 已存在则跳过
#   ./scripts/make-sample-repo.sh --reset    # 旧仓库移到 <路径>.bak-<时间戳>（不删除），再重建
# 位置：PAGENTOS_REPO_PATH，不设置时为 ${PAGENTOS_DATA_DIR:-~/pagentos-data}/repos/sample-app
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/evals/fixtures/sample-app"
DEST="${PAGENTOS_REPO_PATH:-${PAGENTOS_DATA_DIR:-$HOME/pagentos-data}/repos/sample-app}"

if [ "${1:-}" = "--reset" ] && [ -e "$DEST" ]; then
  BACKUP="$DEST.bak-$(date +%Y%m%d%H%M%S)"
  mv "$DEST" "$BACKUP"
  echo "moved old sample repo to $BACKUP"
fi

if [ -d "$DEST/.git" ]; then
  echo "sample repo exists: $DEST ($(git -C "$DEST" rev-parse --short HEAD))"
  exit 0
fi

mkdir -p "$DEST"
cp -R "$SRC"/. "$DEST"/
mv "$DEST/gitignore" "$DEST/.gitignore"

export GIT_AUTHOR_NAME="pagent fixture" GIT_AUTHOR_EMAIL="fixture@pagentos.invalid"
export GIT_COMMITTER_NAME="pagent fixture" GIT_COMMITTER_EMAIL="fixture@pagentos.invalid"
export GIT_AUTHOR_DATE="2026-11-27T00:00:00Z" GIT_COMMITTER_DATE="2026-11-27T00:00:00Z"

git -C "$DEST" init -q -b main
git -C "$DEST" add -A
git -C "$DEST" -c commit.gpgsign=false commit -q -m "Initial sample-app"
echo "created sample repo: $DEST ($(git -C "$DEST" rev-parse --short HEAD))"
