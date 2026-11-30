#!/usr/bin/env bash
# 为 MVP 准备独立的 Hermes profile（默认名 pagentos），不改动 default profile。
#
#   integrations/hermes/setup-profile.sh                        # 只打印将要执行的操作（dry run）
#   integrations/hermes/setup-profile.sh --apply                # 执行
#   integrations/hermes/setup-profile.sh --source zhongtai ...  # 同时让该 profile 默认使用 pagent 源 zhongtai
#
# 执行内容（全部幂等）：
#   1. hermes profile create <name> --clone --no-alias
#      复制 default profile 的 config.yaml、.env、SOUL.md、skills、MEMORY.md/USER.md；
#      不复制会话、cron、webhook 订阅；不创建 ~/.local/bin 别名。
#   2. 把本仓库的 pagent-delegate Skill 以符号链接放入该 profile 的 skills/pagentos/。
#   3. 在该 profile 的 .env 末尾追加 PAGENTOS_HOME=<本仓库路径>（不触碰已有内容）。
#   4. 给了 --source 时，再追加 PAGENT_SOURCE=<名称>。已有不同的 PAGENT_SOURCE 时报错退出，不改写。
#   5. 在该 profile 中关闭 kanban dispatcher（任务只由 Paperclip 调度）。
# 回滚：hermes profile delete <name>
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROFILE="${PAGENT_HERMES_PROFILE:-pagentos}"
APPLY=0
SOURCE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1 ;;
    --source) SOURCE="${2:-}"; [ -n "$SOURCE" ] || { echo "--source needs a name" >&2; exit 2; }; shift ;;
    *) echo "usage: $0 [--apply] [--source NAME]" >&2; exit 2 ;;
  esac
  shift
done

run() {
  if [ "$APPLY" = 1 ]; then echo "+ $*"; "$@"; else echo "[dry-run] $*"; fi
}

command -v hermes >/dev/null || { echo "hermes not found on PATH" >&2; exit 1; }
HOME_DIR="$HOME/.hermes/profiles/$PROFILE"
ENV_FILE="$HOME_DIR/.env"

# 在做任何改动之前检查 --source：名称合法、源已存在、profile 中没有指向别处的 PAGENT_SOURCE
CURRENT_SOURCE=""
if [ -n "$SOURCE" ]; then
  [[ "$SOURCE" =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]] || { echo "invalid source name: $SOURCE" >&2; exit 2; }
  if [ "$SOURCE" != default ] && [ ! -f "$ROOT/.runtime/sources/$SOURCE.env" ]; then
    echo "unknown pagent source $SOURCE: import it first (bin/pagent source add), see bin/pagent source list" >&2; exit 1
  fi
  CURRENT_SOURCE="$(grep -E '^PAGENT_SOURCE=' "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- || true)"
  if [ -n "$CURRENT_SOURCE" ] && [ "$CURRENT_SOURCE" != "$SOURCE" ]; then
    echo "PAGENT_SOURCE is already $CURRENT_SOURCE in $ENV_FILE; change it there by hand if that is intended" >&2; exit 1
  fi
fi

if hermes profile list 2>/dev/null | grep -qE "^[[:space:]◆]*$PROFILE[[:space:]]"; then
  echo "profile $PROFILE exists"
else
  run hermes profile create "$PROFILE" --clone --no-alias --description "Personal Agent OS: delegates coding work to Paperclip/Codex via pagent"
fi

SKILL_DIR="$HOME_DIR/skills/pagentos"
run mkdir -p "$SKILL_DIR"
run ln -sfn "$ROOT/integrations/hermes/skills/pagent-delegate" "$SKILL_DIR/pagent-delegate"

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

if [ -n "$SOURCE" ]; then
  if [ "$CURRENT_SOURCE" = "$SOURCE" ]; then
    echo "PAGENT_SOURCE=$SOURCE already set in $ENV_FILE"
  elif [ "$APPLY" = 1 ]; then
    printf '\n# pagent source used by Hermes (added by integrations/hermes/setup-profile.sh)\nPAGENT_SOURCE=%s\n' "$SOURCE" >>"$ENV_FILE"
    echo "+ appended PAGENT_SOURCE=$SOURCE to $ENV_FILE"
  else
    echo "[dry-run] append PAGENT_SOURCE=$SOURCE to $ENV_FILE"
  fi
fi

run hermes -p "$PROFILE" config set kanban.dispatch_in_gateway false
run hermes -p "$PROFILE" config set kanban.auto_decompose false

echo
echo "verify with:"
echo "  hermes -p $PROFILE skills list | grep pagent"
echo "  hermes -p $PROFILE chat -Q --source tool -q '运行 \"\$PAGENTOS_HOME/bin/pagent\" info 并告诉我测试仓库路径'"
