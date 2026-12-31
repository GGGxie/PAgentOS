#!/usr/bin/env bash
# 准备 deploy/docker 的 Docker Compose 部署（Linux 开发机，见 docs/adr/0007-container-deployment.md、ADR-0008）。
# 不需要 sudo，不启动容器，可重复执行：
#
#   scripts/docker-setup.sh
#
# 1. uv sync：宿主机上 bin/pagentos 用的 .venv
# 2. 数据目录（默认 ~/pagentos-data，权限 700）：codex-<版本>/ 与链接 bin/codex（Paperclip 锁定的版本，按 lockfile
#    校验 sha512，含沙箱用的 bubblewrap）、repos/sample-app（测试仓库）、worktrees/
# 3. deploy/docker/.env：Compose 变量（路径、uid/gid、端口，不含密钥），每次运行都重新生成；
#    deploy/hermes/.env：在容器里运行的 Hermes 的变量（容器名、uid/gid、Hermes 主目录、技能目录）
# 4. deploy/docker/paperclip.env：Paperclip 的签名密钥（权限 600），只在不存在时生成。不要更换：
#    更换 BETTER_AUTH_SECRET 会让所有登录失效
#
# 可调的变量（不设置时沿用 .env 里的值，没有再用默认值）：
#   PAGENTOS_DATA_DIR          数据目录，必须在本仓库之外（旧版 .env 里的 PAGENT_DATA_DIR 也会沿用）
#   PAGENTOS_PORT              端口，默认 3100（宿主机 127.0.0.1 和容器内相同）
#   PAGENTOS_TRUSTED_ORIGINS   浏览器经端口转发用其他本地端口访问时的地址，逗号分隔，例如 http://localhost:3101
#   PAGENTOS_DOCKER_NAME       容器、数据卷和 Compose 项目名里的名字，默认是用户名。同一个用户在这台机器上再起一套
#                              （例如在临时克隆里验证部署）时换一个，否则会用上正式部署的容器和数据卷
#   PAGENTOS_HERMES_HOME       deploy/hermes 的 Hermes 主目录，默认 $HERMES_HOME 或 ~/.hermes
#   PAGENTOS_SKIP_SAMPLE_REPO  为 1 时不建测试仓库（setup.sh --restore 用：仓库来自备份）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
DOCKER_DIR="$ROOT/deploy/docker"
COMPOSE_ENV="$DOCKER_DIR/.env"
SECRETS="$DOCKER_DIR/paperclip.env"
PY="$ROOT/.venv/bin/python"
# 数据目录会写进 .env 并作为挂载路径：不允许空格、冒号、逗号、$ 等会破坏挂载定义或变量替换的字符
SAFE_PATH='^/[A-Za-z0-9._/-]+$'

die() { echo "docker-setup: $*" >&2; exit 1; }
# 已有 .env 中某个键的值（原样读取，不做 shell 展开）
saved() { if [ -f "$COMPOSE_ENV" ]; then sed -n "s/^$1=//p" "$COMPOSE_ENV" | tail -n 1; fi; }
safe_path() { [[ "$2" =~ $SAFE_PATH ]] || die "$1 '$2' contains characters that cannot be used in a mount path"; }

[ "$(uname -s)" = "Linux" ] || die "the Docker deployment is for Linux hosts; on a Mac use scripts/setup.sh (host install)"
# 测试仓库和 bin/pagentos apply 在宿主机上用 git（git init -b 需要 2.28+；CentOS 7 自带的是 1.8）
GIT_VERSION="$(git --version | awk '{print $3}')"
printf '2.28\n%s\n' "$GIT_VERSION" | sort -V -C || die "git $GIT_VERSION ($(command -v git)) is too old: put git 2.28+ first in PATH"
UV="$(command -v uv || true)"
UV="${UV:-$HOME/.local/bin/uv}"
[ -x "$UV" ] || die "uv not found; install it first (https://docs.astral.sh/uv/getting-started/installation/)"

# 1. bin/pagentos 的 Python 环境（只在宿主机上用，不挂进容器）
(cd "$ROOT" && "$UV" sync)

# 2. 数据目录
DATA="${PAGENTOS_DATA_DIR:-$(saved PAGENTOS_DATA_DIR)}"
DATA="${DATA:-$(saved PAGENT_DATA_DIR)}"
DATA="$(readlink -m "${DATA:-$HOME/pagentos-data}")"
safe_path "PAGENTOS_DATA_DIR" "$DATA"
case "$DATA/" in
  "$ROOT"/*) die "PAGENTOS_DATA_DIR $DATA must be outside the checkout $ROOT" ;;
esac
# 数据目录可写地挂进容器：不能是主目录或它的上级（会暴露 ~/.ssh 等），也不能包含本仓库
for inner in "$(readlink -f "$HOME")" "$ROOT"; do
  case "$inner/" in
    "$DATA"/*) die "PAGENTOS_DATA_DIR $DATA contains $inner; use a dedicated directory such as ~/pagentos-data" ;;
  esac
done
mkdir -p "$DATA/bin" "$DATA/repos" "$DATA/worktrees"
DATA="$(cd "$DATA" && pwd -P)"
chmod 700 "$DATA"
"$PY" "$ROOT/scripts/fetch-codex.py" "$DATA"
# 恢复备份时（setup.sh --restore）测试仓库来自备份：恢复不覆盖已有的仓库，所以先不建，恢复之后再补
if [ "${PAGENTOS_SKIP_SAMPLE_REPO:-0}" != 1 ]; then
  PAGENTOS_REPO_PATH="$DATA/repos/sample-app" "$ROOT/scripts/make-sample-repo.sh"
fi
# board key 写在 .runtime/pagentos.env，只给本用户读
mkdir -p "$ROOT/.runtime"
chmod 700 "$ROOT/.runtime"

# 3. Compose 变量
PORT="${PAGENTOS_PORT:-$(saved PAGENTOS_PORT)}"
PORT="${PORT:-3100}"
[[ "$PORT" =~ ^[0-9]+$ ]] && [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "invalid PAGENTOS_PORT '$PORT'"
if [ -n "${PAGENTOS_TRUSTED_ORIGINS+set}" ]; then ORIGINS="$PAGENTOS_TRUSTED_ORIGINS"; else ORIGINS="$(saved PAGENTOS_TRUSTED_ORIGINS)"; fi
[[ "$ORIGINS" =~ ^[A-Za-z0-9.:/,_-]*$ ]] || die "invalid PAGENTOS_TRUSTED_ORIGINS '$ORIGINS' (comma separated, e.g. http://localhost:3101)"
# Docker 守护进程是多人共用的：容器、数据卷和 Compose 项目名都带上用户名，避免与其他人的同名项目冲突
NAME="${PAGENTOS_DOCKER_NAME:-$(saved PAGENTOS_DOCKER_NAME)}"
NAME="${NAME:-$(id -un)}"
NAME="$(printf '%s' "$NAME" | tr -c 'A-Za-z0-9_.-' '-')"
# 临时文件以 .env 结尾，中途退出时留下的文件同样被 .gitignore 排除
tmp="$(mktemp --suffix=.env "$DOCKER_DIR/.compose-XXXXXX")"
cat >"$tmp" <<EOF
# Written by scripts/docker-setup.sh on every run; change values through its variables (see the script header).
# Docker Compose variables of deploy/docker, no secrets. The data directory is mounted into the container at the same path.
PAGENTOS_DOCKER_NAME=$NAME
COMPOSE_PROJECT_NAME=pagentos_$NAME
PAGENTOS_CONTAINER=pagentos-paperclip-$NAME
PAGENTOS_PORT=$PORT
PAGENTOS_TRUSTED_ORIGINS=$ORIGINS
PAGENTOS_UID=$(id -u)
PAGENTOS_GID=$(id -g)
PAGENTOS_DATA_DIR=$DATA
EOF
mv "$tmp" "$COMPOSE_ENV"
echo "wrote $COMPOSE_ENV"

# 3b. deploy/hermes/.env：在容器里运行的 Hermes（#52）。主目录默认 ~/.hermes（HERMES_HOME 有值时用它），
#     技能目录是本仓库的 hermes/skills，两者都挂进容器
HERMES_ENV="$ROOT/deploy/hermes/.env"
HERMES_DIR="${PAGENTOS_HERMES_HOME:-}"
[ -n "$HERMES_DIR" ] || { [ ! -f "$HERMES_ENV" ] || HERMES_DIR="$(sed -n 's/^PAGENTOS_HERMES_HOME=//p' "$HERMES_ENV" | tail -n 1)"; }
HERMES_DIR="$(readlink -m "${HERMES_DIR:-${HERMES_HOME:-$HOME/.hermes}}")"
safe_path "PAGENTOS_HERMES_HOME" "$HERMES_DIR"
safe_path "the checkout" "$ROOT"
tmp="$(mktemp --suffix=.env "$ROOT/deploy/hermes/.compose-XXXXXX")"
cat >"$tmp" <<EOF
# Written by scripts/docker-setup.sh on every run; change values through its variables (see the script header).
# Docker Compose variables of deploy/hermes, no secrets.
COMPOSE_PROJECT_NAME=pagentos_hermes_$NAME
PAGENTOS_HERMES_CONTAINER=pagentos-hermes-$NAME
PAGENTOS_UID=$(id -u)
PAGENTOS_GID=$(id -g)
PAGENTOS_HERMES_HOME=$HERMES_DIR
PAGENTOS_HERMES_SKILLS=$ROOT/hermes/skills
EOF
mv "$tmp" "$HERMES_ENV"
echo "wrote $HERMES_ENV"

# 4. Paperclip 的签名密钥：只生成一次
if [ ! -f "$SECRETS" ]; then
  (umask 077 && "$PY" - "$SECRETS" <<'EOF'
import secrets
import sys

with open(sys.argv[1], "x", encoding="utf-8") as fh:
    fh.write("# Written by scripts/docker-setup.sh: Paperclip signing secrets. Keep mode 600; never commit or share.\n"
             "# Keep them unchanged: a new BETTER_AUTH_SECRET signs everyone out, a new agent JWT secret ends running agent tokens.\n")
    for name in ("BETTER_AUTH_SECRET", "PAPERCLIP_TOOL_ACTION_SIGNING_SECRET", "PAPERCLIP_AGENT_JWT_SECRET"):
        fh.write(f"{name}={secrets.token_hex(32)}\n")
EOF
  )
  echo "generated $SECRETS (mode 600)"
else
  chmod 600 "$SECRETS"
  echo "kept $SECRETS"
fi

URL_FLAG=""
[ "$PORT" = "3100" ] || URL_FLAG=" --url http://127.0.0.1:$PORT"
# 用户在 docker 组里时不需要 sudo
SUDO=""
docker info >/dev/null 2>&1 || SUDO="sudo "
cat <<EOF

Ready. Next steps:
  1. Start Paperclip (after changing docker-compose.yml or .env, run it again to recreate the container):
       cd $DOCKER_DIR && ${SUDO}docker-compose up -d
  2. Check that the Codex sandbox works inside the container (expected: workspace-ok, then "Read-only file
     system" for /paperclip, net-blocked, rc=3):
       ${SUDO}docker exec -u node -w /tmp pagentos-paperclip-$NAME $DATA/bin/codex sandbox \\
         -c 'sandbox_mode="workspace-write"' -c sandbox_workspace_write.network_access=false -- \\
         /bin/sh -c 'touch ok && echo workspace-ok; touch /paperclip/probe; curl -s -m 5 https://github.com >/dev/null || echo net-blocked; exit 3'; echo rc=\$?
     The compose file turns off the container's seccomp filter so that bubblewrap can create its namespaces
     (choice A of docs/adr/0007-container-deployment.md). If the check still fails, see choice B in the
     security_opt comment of $DOCKER_DIR/docker-compose.yml.
  3. Forward port $PORT of this machine and open http://localhost:$PORT in a browser:
     sign up, then claim the instance as its first admin.
  4. bin/pagentos board-login$URL_FLAG
     (approve the printed link in that browser; the board API key goes to .runtime/pagentos.env)
  5. The model gateway: cp paperclip/pagentos.example.yaml $DATA/pagentos.yaml and edit codexGateway, then
       bin/pagentos apply$URL_FLAG --codex-api-key-file <key file, mode 600>
     (add --isolation container only for choice B of step 2)
  6. Connect Hermes where it runs (it changes ~/.hermes):
       bin/pagentos hermes-config$URL_FLAG, then hermes mcp login paperclip --flow device
EOF
