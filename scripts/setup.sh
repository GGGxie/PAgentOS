#!/usr/bin/env bash
# 一键部署（ADR-0008）：新机器上 git clone 之后运行。可重复执行，已完成的步骤会跳过。
#
#   scripts/setup.sh [--yes] [--skip-hermes] [--restore BACKUP] [--codex-api-key-file FILE] [--isolation container]
#
#   --yes                    不询问，按默认的"是"执行（认领管理员、批准 board key、批准 MCP 连接仍要在浏览器里完成）
#   --skip-hermes            只部署 Paperclip，不碰 Hermes
#   --restore BACKUP         先恢复 bin/pagentos backup 生成的备份：宿主机安装在数据目录里还没有实例时，Docker 部署在
#                            还没有容器和数据卷时；另一种部署的备份也可以。备份里有 Hermes 时询问是否 hermes import
#   --codex-api-key-file F   模型网关的 key（权限 600），交给 bin/pagentos apply；只在第一次或轮换时需要
#   --isolation container    Docker 部署选了 ADR-0007 的方案 B 时
#
# Mac：宿主机安装（scripts/paperclip.sh）。Linux：Docker 部署（scripts/docker-setup.sh；用户不在 docker 组里时，
# docker 命令用 sudo 执行）。
# 两者都是 authenticated 模式。宿主机安装的全部状态在数据目录（PAGENTOS_DATA_DIR，默认 ~/pagentos-data）；
# Docker 部署的 Paperclip 实例（数据库、secret 主密钥等）在 Docker 数据卷里，仓库、worktree、codex 在数据目录。
#
# 步骤：
#   1. uv sync
#   2. 部署固定版本的 Paperclip（--restore 时先恢复备份），启动
#   3. 第一次部署时提示在浏览器里注册并认领管理员，等待完成
#   4. bin/pagentos board-login：已保存的 key 有效时跳过，否则打印链接，在浏览器里批准
#   5. bin/pagentos apply：实验开关、公司、代理、指令、项目
#   6. Hermes：没有安装或版本太旧（没有 MCP 设备码登录）时询问是否安装或升级；合并连接配置（询问）；
#      hermes mcp login（在浏览器里批准）
#   7. 自检：bin/pagentos info、hermes mcp test paperclip
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
PAGENTOS="$ROOT/bin/pagentos"
PY="$ROOT/.venv/bin/python"
HERMES_INSTALL="curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash"
YES=0 SKIP_HERMES=0 RESTORE="" KEY_FILE="" ISOLATION=""

die() { echo "setup: $*" >&2; exit 1; }
step() { printf '\n==> %s\n' "$*" >&2; }
note() { echo "    $*" >&2; }
confirm() {
  [ "$YES" = 1 ] && return 0
  local answer=""
  read -r -p "    $1 [y/N] " answer </dev/tty || return 1
  [[ "$answer" =~ ^[Yy] ]]
}
# bin/pagentos 输出的 JSON：失败时打印错误并退出；成功时打印给定字段
show() {
  "$PY" -c '
import json, sys
r = json.load(sys.stdin)
if not r.get("ok"):
    print("    error:", (r.get("error") or {}).get("message"), file=sys.stderr)
    sys.exit(1)
for key in sys.argv[1:]:
    if key in r:
        print(f"    {key}: {json.dumps(r[key], ensure_ascii=False)}", file=sys.stderr)
' "$@"
}
health_field() { curl -fsS -m 3 "$URL/api/health" 2>/dev/null | "$PY" -c 'import json,sys; print(json.load(sys.stdin).get(sys.argv[1]) or "")' "$1" 2>/dev/null || true; }

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1 ;;
    --skip-hermes) SKIP_HERMES=1 ;;
    --restore) RESTORE="$(cd "${2:?--restore needs a backup directory}" && pwd -P)"; shift ;;
    --codex-api-key-file) KEY_FILE="${2:?--codex-api-key-file needs a file}"; shift ;;
    --isolation) ISOLATION="${2:?--isolation needs a value}"; shift ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) die "unknown option $1 (see scripts/setup.sh --help)" ;;
  esac
  shift
done

step "1. Python environment (uv sync)"
UV="$(command -v uv || true)"
UV="${UV:-$HOME/.local/bin/uv}"
[ -x "$UV" ] || die "uv not found; install it first: curl -LsSf https://astral.sh/uv/install.sh | sh"
(cd "$ROOT" && "$UV" sync -q)

case "$(uname -s)" in
  Darwin)
    step "2. Paperclip (host install)"
    if CHECK="$("$ROOT/scripts/paperclip.sh" check-install 2>&1)"; then
      note "installed: $CHECK"
      "$ROOT/scripts/paperclip.sh" ensure-codex >/dev/null
    else
      note "$CHECK"
      # npm ci 会先删掉 node_modules：不在运行中的服务器下面重装
      if "$ROOT/scripts/paperclip.sh" status >/dev/null 2>&1; then
        confirm "Stop the running Paperclip to reinstall it (scripts/paperclip.sh stop)?" \
          || die "stop Paperclip, then run scripts/setup.sh again"
        "$ROOT/scripts/paperclip.sh" stop >&2
      fi
      note "installing the pinned Paperclip (scripts/paperclip.sh install)"
      "$ROOT/scripts/paperclip.sh" install >&2
    fi
    ENV_OUT="$("$ROOT/scripts/paperclip.sh" env)"
    DATA="$(sed -n 's/^PAGENTOS_DATA_DIR=//p' <<<"$ENV_OUT")"
    INSTANCE="$(sed -n 's/^PAPERCLIP_HOME=//p' <<<"$ENV_OUT")/instances/$(sed -n 's/^PAPERCLIP_INSTANCE_ID=//p' <<<"$ENV_OUT")"
    if [ -n "$RESTORE" ]; then
      if [ -e "$INSTANCE" ]; then
        note "restore skipped: $DATA already has a Paperclip instance ($INSTANCE). To restore into this data directory,"
        note "stop Paperclip and move that directory away first."
      else
        note "restoring $RESTORE into $DATA"
        "$PAGENTOS" restore "$RESTORE" --data-dir "$DATA" | show repos counts
      fi
    fi
    PAGENTOS_DATA_DIR="$DATA" "$ROOT/scripts/make-sample-repo.sh" >&2
    PORT="$(sed -n 's/^PORT=//p' <<<"$("$ROOT/scripts/paperclip.sh" env)")"
    URL="http://127.0.0.1:$PORT"
    if [ -n "$(health_field status)" ]; then
      note "Paperclip answers at $URL"
    else
      "$ROOT/scripts/paperclip.sh" start
    fi
    ;;
  Linux)
    step "2. Paperclip (Docker deployment)"
    # --restore：测试仓库来自备份（恢复不覆盖已有的仓库），恢复之后再补
    if [ -n "$RESTORE" ]; then
      PAGENTOS_SKIP_SAMPLE_REPO=1 "$ROOT/scripts/docker-setup.sh" >&2
    else
      "$ROOT/scripts/docker-setup.sh" >&2
    fi
    COMPOSE_ENV="$ROOT/deploy/docker/.env"
    PORT="$(sed -n 's/^PAGENTOS_PORT=//p' "$COMPOSE_ENV")"
    DATA="$(sed -n 's/^PAGENTOS_DATA_DIR=//p' "$COMPOSE_ENV")"
    CONTAINER="$(sed -n 's/^PAGENTOS_CONTAINER=//p' "$COMPOSE_ENV")"
    URL="http://127.0.0.1:$PORT"
    # 用户在 docker 组里时不需要 sudo
    SUDO=""
    docker info >/dev/null 2>&1 || SUDO="sudo"
    as_docker_user() { if [ -n "$SUDO" ]; then sudo "$@"; else "$@"; fi; }
    if [ -n "$RESTORE" ]; then
      # 恢复到新的数据卷，在第一次创建容器之前（#42）。bin/pagentos 直接调用 docker，不经过 sudo
      [ -z "$SUDO" ] || die "--restore needs docker without sudo (bin/pagentos runs docker itself): add $(id -un) to the docker group"
      if docker container inspect "$CONTAINER" >/dev/null 2>&1 || docker volume inspect "$CONTAINER-data" >/dev/null 2>&1; then
        note "restore skipped: this machine already has the Paperclip container $CONTAINER or its volume $CONTAINER-data."
        note "To restore into this deployment, remove both first (docker-compose down -v deletes its data: only when it is not needed)."
      else
        note "restoring $RESTORE into a new Docker volume $CONTAINER-data"
        "$PAGENTOS" restore "$RESTORE" | show repos counts signing_secrets
      fi
      PAGENTOS_REPO_PATH="$DATA/repos/sample-app" "$ROOT/scripts/make-sample-repo.sh" >&2
    fi
    if [ -n "$(health_field status)" ]; then
      note "Paperclip answers at $URL"
    else
      confirm "Start the container now (${SUDO:+sudo }docker-compose up -d in deploy/docker)?" \
        || die "start it yourself (cd deploy/docker && ${SUDO:+sudo }docker-compose up -d), then run scripts/setup.sh again"
      (cd "$ROOT/deploy/docker" && as_docker_user docker-compose up -d)
    fi
    if [ "$ISOLATION" != "container" ]; then
      # 刚创建的容器里，入口脚本还没把 node 改成宿主机用户时，docker exec -u node 进不了数据目录（Permission denied）：
      # 等服务器回答再检查
      for _ in $(seq 1 90); do [ -n "$(health_field status)" ] && break; sleep 2; done
      note "checking that the Codex sandbox works inside the container"
      rc=0
      out="$(as_docker_user docker exec -u node -w /tmp "$CONTAINER" "$DATA/bin/codex" sandbox \
        -c 'sandbox_mode="workspace-write"' -c sandbox_workspace_write.network_access=false -- \
        /bin/sh -c 'touch ok && echo workspace-ok; touch /paperclip/probe; curl -s -m 5 https://github.com >/dev/null || echo net-blocked; exit 3' 2>&1)" || rc=$?
      if [ "$rc" = 3 ] && grep -q workspace-ok <<<"$out" && grep -q net-blocked <<<"$out" && grep -q "Read-only file system" <<<"$out"; then
        note "sandbox works"
      else
        echo "$out" >&2
        die "the Codex sandbox does not work in the container (rc=$rc). deploy/docker/docker-compose.yml turns off the
container's seccomp filter for it (choice A of docs/adr/0007-container-deployment.md): if the container was created
from an older compose file, recreate it (cd deploy/docker && ${SUDO:+sudo }docker-compose up -d) and run
scripts/setup.sh again. If the kernel does not allow unprivileged user namespaces, use choice B, described in the
security_opt comment of docker-compose.yml, and run scripts/setup.sh again with --isolation container"
      fi
    fi
    ;;
  *) die "unsupported system $(uname -s)" ;;
esac

for _ in $(seq 1 90); do [ -n "$(health_field status)" ] && break; sleep 2; done
[ -n "$(health_field status)" ] || die "Paperclip does not answer at $URL"
[ "$(health_field deploymentMode)" = "authenticated" ] || die "Paperclip at $URL is not in authenticated mode"

step "3. Instance admin"
if [ "$(health_field bootstrapStatus)" = "bootstrap_pending" ]; then
  note "Open http://localhost:$PORT in a browser, sign up, and claim the instance as its first admin. Waiting ..."
  until [ "$(health_field bootstrapStatus)" != "bootstrap_pending" ]; do sleep 3; done
fi
note "the instance has an admin"

step "4. Board API key (bin/pagentos board-login)"
"$PAGENTOS" board-login --url "$URL" | show changed message key_expires_at

step "5. Paperclip configuration (bin/pagentos apply)"
[ -f "$DATA/pagentos.yaml" ] || note "no $DATA/pagentos.yaml: Codex uses its own login (scripts/paperclip.sh codex-login on a host install). For the company model gateway, see paperclip/pagentos.example.yaml"
APPLY_ARGS=(--url "$URL")
[ -z "$KEY_FILE" ] || APPLY_ARGS+=(--codex-api-key-file "$KEY_FILE")
[ -z "$ISOLATION" ] || APPLY_ARGS+=(--isolation "$ISOLATION")
"$PAGENTOS" apply "${APPLY_ARGS[@]}" | show changes drift agents

if [ "$SKIP_HERMES" = 1 ]; then
  step "6. Hermes: skipped (--skip-hermes)"
else
  step "6. Hermes"
  # Assistant MCP 需要 Hermes 的 MCP OAuth 设备码登录（v0.23.5 实测）
  hermes_ready() { local h; h="$(hermes_bin)"; [ -n "$h" ] && "$h" mcp login --help 2>/dev/null | grep -q -- '--flow'; }
  if [ -n "${CONTAINER:-}" ]; then
    # Docker 部署（Linux 开发机）：Hermes 也在容器里运行（deploy/hermes，#52）。这台机器的 glibc 装不了最新版 Hermes
    HERMES_ENV="$ROOT/deploy/hermes/.env"
    HERMES_DIR="$(sed -n 's/^PAGENTOS_HERMES_HOME=//p' "$HERMES_ENV")"
    HERMES_CONTAINER="$(sed -n 's/^PAGENTOS_HERMES_CONTAINER=//p' "$HERMES_ENV")"
    hermes_bin() { echo "$ROOT/bin/hermes"; }
    hermes_running() { [ "$(as_docker_user docker inspect -f '{{.State.Running}}' "$HERMES_CONTAINER" 2>/dev/null)" = true ]; }
    if ! hermes_running; then
      note "Hermes runs in a container on this machine (deploy/hermes, the official image)"
      if pgrep -u "$(id -u)" -f 'hermes.* gateway' >/dev/null 2>&1; then
        die "a Hermes gateway runs on this host, and the container would use the same $HERMES_DIR: stop it (hermes gateway stop), then run scripts/setup.sh again"
      fi
      if confirm "Start Hermes in the container with $HERMES_DIR as its home? The container upgrades the files there to its Hermes version; a copy is kept first"; then
        if [ -d "$HERMES_DIR" ] && [ -n "$(ls -A "$HERMES_DIR")" ]; then
          COPY="$HERMES_DIR.bak-$(date +%Y%m%d-%H%M%S).tar.gz"
          # 不含宿主机安装的代码目录 hermes-agent（可以重装）；里面有密钥，只给本用户读
          (umask 077 && tar -C "$HERMES_DIR" --exclude=./hermes-agent -czf "$COPY" .)
          note "kept a copy of $HERMES_DIR in $COPY (without the hermes-agent code checkout)"
        fi
        # 目录不存在时 docker 会以 root 创建它
        mkdir -p "$HERMES_DIR" && chmod 700 "$HERMES_DIR"
        (cd "$ROOT/deploy/hermes" && as_docker_user docker-compose up -d)
        for _ in $(seq 1 60); do hermes_ready && break; sleep 3; done
        note "From now on use $ROOT/bin/hermes (it runs hermes in the container), not a hermes installed on this host"
      fi
    fi
  else
    HERMES_DIR="${HERMES_HOME:-$HOME/.hermes}"
    hermes_bin() { command -v hermes 2>/dev/null || { [ -x "$HOME/.local/bin/hermes" ] && echo "$HOME/.local/bin/hermes"; } || true; }
    if ! hermes_ready; then
      if [ -n "$(hermes_bin)" ]; then
        note "$("$(hermes_bin)" --version 2>/dev/null | head -n 1) has no MCP device login (hermes mcp login --flow)"
        if confirm "Update Hermes to the latest version (hermes update)?"; then "$(hermes_bin)" update; fi
      else
        note "Hermes is not installed"
        if confirm "Install it ($HERMES_INSTALL)?"; then bash -c "$HERMES_INSTALL"; fi
      fi
    fi
  fi
  if ! hermes_ready; then
    note "Hermes is not running, missing or too old: the Hermes steps are skipped. Start, install or update it, then run scripts/setup.sh again."
  else
    H="$(hermes_bin)"
    # 每次带 --restore 都询问：上一次运行可能在恢复之后、导入之前就停了
    if [ -n "$RESTORE" ] && [ -f "$RESTORE/hermes-backup.zip" ] \
      && confirm "Import the Hermes backup into $HERMES_DIR (memory, sessions, skills; Hermes asks before overwriting files)?"; then
      if [ -n "${CONTAINER:-}" ]; then
        # 容器里只看得到 Hermes 主目录：先把备份复制进去。docker cp 建出的文件属于 root（加 -a 在 Docker 20.10 上
        # 也一样），改成宿主机用户，也就是容器里的 hermes 用户。gateway 占着主目录时 hermes import 拒绝导入：先停掉
        # gateway，导入后重启容器，由容器的主进程把 gateway 拉起来（停掉的 gateway 不会被 gateway restart 拉起来）
        # （2026-12-31 实测，#42）
        as_docker_user docker cp "$RESTORE/hermes-backup.zip" "$HERMES_CONTAINER:/tmp/hermes-backup.zip"
        as_docker_user docker exec "$HERMES_CONTAINER" chown "$(id -u):$(id -g)" /tmp/hermes-backup.zip
        "$H" gateway stop >/dev/null 2>&1 || true
        "$H" import /tmp/hermes-backup.zip || note "hermes import failed; the backup stays in $RESTORE/hermes-backup.zip"
        as_docker_user docker exec "$HERMES_CONTAINER" rm -f /tmp/hermes-backup.zip
        as_docker_user docker restart "$HERMES_CONTAINER" >/dev/null
        for _ in $(seq 1 60); do hermes_ready && break; sleep 3; done
      else
        "$H" import "$RESTORE/hermes-backup.zip"
      fi
    fi
    # || true：hermes-config 失败时退出码非 0，set -e 会在这里直接退出，下面的 die 就打印不出原因
    CHANGED="$("$PAGENTOS" hermes-config --url "$URL" --hermes-home "$HERMES_DIR" --dry-run | "$PY" -c 'import json,sys; r=json.load(sys.stdin); print(r.get("changed") if r.get("ok") else "error: " + str((r.get("error") or {}).get("message")))' || true)"
    RELOAD=0
    case "$CHANGED" in
      True)
        if confirm "Add the Paperclip connection and the paperclip-work skill to $HERMES_DIR/config.yaml (a backup copy is kept)?"; then
          "$PAGENTOS" hermes-config --url "$URL" --hermes-home "$HERMES_DIR" | show config backup mcp_url
          RELOAD=1
        fi ;;
      False) note "Hermes already has the Paperclip connection" ;;
      *) die "hermes-config: $CHANGED" ;;
    esac
    if [ -f "$HERMES_DIR/mcp-tokens/paperclip.json" ] && "$H" mcp test paperclip >/dev/null 2>&1; then
      note "Hermes is signed in to Paperclip"
    else
      note "Sign Hermes in: open the address Hermes prints in a browser signed in to Paperclip, enter the code it shows, choose the company and approve within 5 minutes"
      "$H" mcp login paperclip --flow device
      RELOAD=1
    fi
    if [ -n "${CONTAINER:-}" ]; then
      # 容器里的 gateway 一直在运行，启动时才连接 MCP 服务器：连接配置或登录变了就重启它（只重启 gateway，不重建容器）
      if [ "$RELOAD" = 1 ]; then "$H" gateway restart >/dev/null && note "restarted the Hermes gateway in the container to load the Paperclip tools"; fi
    else
      note "If the Hermes gateway (Feishu) is running, restart it to load the Paperclip tools: hermes gateway restart"
    fi
  fi
fi

step "7. Check"
"$PAGENTOS" info | show paperclip_ui mcp_url experimental agents projects
if [ "$SKIP_HERMES" = 0 ] && [ -n "${H:-}" ]; then
  "$H" mcp test paperclip >&2 || note "hermes mcp test paperclip failed: run hermes mcp login paperclip --flow device"
fi
step "Done. Paperclip: http://localhost:$PORT  data directory: $DATA"
