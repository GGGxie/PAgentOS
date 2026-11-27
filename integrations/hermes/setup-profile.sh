#!/usr/bin/env bash
# 为 MVP 准备独立的 Hermes profile（默认名 pagentos），不改动 default profile。
#
#   integrations/hermes/setup-profile.sh            # 只打印将要执行的操作（dry run）
#   integrations/hermes/setup-profile.sh --apply    # 执行
#
# 执行内容（全部幂等）：
#   1. hermes profile create <name> --clone --no-alias
#      复制 default profile 的 config.yaml、.env、SOUL.md、skills、MEMORY.md/USER.md；
#      不复制会话、cron、webhook 订阅；不创建 ~/.local/bin 别名。
#   2. 把本仓库的 pagent-delegate Skill 以符号链接放入该 profile 的 skills/pagentos/。
#   3. 在该 profile 的 .env 末尾追加 PAGENTOS_HOME=<本仓库路径>（不触碰已有内容）。
#   4. 在该 profile 中关闭 kanban dispatcher（任务只由 Paperclip 调度）。
# 回滚：hermes profile delete <name>
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROFILE="${PAGENT_HERMES_PROFILE:-pagentos}"
APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1

run() {
  if [ "$APPLY" = 1 ]; then echo "+ $*"; "$@"; else echo "[dry-run] $*"; fi
}

command -v hermes >/dev/null || { echo "hermes not found on PATH" >&2; exit 1; }
HOME_DIR="$HOME/.hermes/profiles/$PROFILE"

if hermes profile list 2>/dev/null | grep -qE "^[[:space:]◆]*$PROFILE[[:space:]]"; then
  echo "profile $PROFILE exists"
else
  run hermes profile create "$PROFILE" --clone --no-alias --description "Personal Agent OS: delegates coding work to Paperclip/Codex via pagent"
fi

SKILL_DIR="$HOME_DIR/skills/pagentos"
run mkdir -p "$SKILL_DIR"
run ln -sfn "$ROOT/integrations/hermes/skills/pagent-delegate" "$SKILL_DIR/pagent-delegate"

ENV_FILE="$HOME_DIR/.env"
if [ -f "$ENV_FILE" ] && grep -q '^PAGENTOS_HOME=' "$ENV_FILE"; then
  echo "PAGENTOS_HOME already set in $ENV_FILE"
else
  if [ "$APPLY" = 1 ]; then
    printf '\n# Personal Agent OS (added by integrations/hermes/setup-profile.sh)\nPAGENTOS_HOME=%s\n' "$ROOT" >>"$ENV_FILE"
    echo "+ appended PAGENTOS_HOME to $ENV_FILE"
  else
    echo "[dry-run] append PAGENTOS_HOME=$ROOT to $ENV_FILE"
  fi
fi

run hermes -p "$PROFILE" config set kanban.dispatch_in_gateway false
run hermes -p "$PROFILE" config set kanban.auto_decompose false

echo
echo "verify with:"
echo "  hermes -p $PROFILE skills list | grep pagent"
echo "  hermes -p $PROFILE chat -Q --source tool -q '运行 \"\$PAGENTOS_HOME/bin/pagent\" info 并告诉我测试仓库路径'"
