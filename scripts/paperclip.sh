#!/usr/bin/env bash
# 管理项目内的 Paperclip 实例（local_trusted，只监听 127.0.0.1；只适合单人使用的机器）。
#
#   scripts/paperclip.sh install      npm ci 固定版本，补齐内嵌 PostgreSQL 符号链接
#   scripts/paperclip.sh link-codex   把 Paperclip 依赖中固定版本的 codex 链接到 .runtime/bin/codex（CODEX_BIN 可覆盖）
#   scripts/paperclip.sh ensure-codex 检查 codex 链接，缺失或失效时重新链接（run 会自动执行）
#   scripts/paperclip.sh codex-login  为 Paperclip 单独登录 Codex（CODEX_HOME=.runtime/codex-home）
#   scripts/paperclip.sh run          前台运行（首次运行会先 onboard）
#   scripts/paperclip.sh start|stop   后台运行 / 停止（日志 .runtime/logs/paperclip.log）
#   scripts/paperclip.sh status       健康检查
#   scripts/paperclip.sh backup [--to DIR]  立即备份数据库（默认写入实例备份目录）
#   scripts/paperclip.sh restore-drill      恢复演练：备份 → 恢复到临时数据库 → 与运行中实例比对
#   scripts/paperclip.sh env          打印服务器使用的环境变量（不含密钥）
#
# 端口：默认取实例配置中的端口（首次为 3100）。PORT=<端口> 启动时改用该端口并写入实例配置，
# 之后用 bin/pagent bootstrap --url http://127.0.0.1:<端口> 更新 pagent 的地址。
# 端口已被占用时拒绝启动：Paperclip 自己会悄悄换到下一个空闲端口，pagent 就会连到占用者。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="$ROOT/.runtime"
DEPLOY="$ROOT/deploy/paperclip"
NODE_BIN="$RUNTIME/toolchain/node/bin"
PAPERCLIP="$DEPLOY/node_modules/.bin/paperclipai"
PIDFILE="$RUNTIME/paperclip.pid"
LOGFILE="$RUNTIME/logs/paperclip.log"

export PAPERCLIP_HOME="${PAPERCLIP_HOME:-$RUNTIME/paperclip}"
export PAPERCLIP_INSTANCE_ID="${PAPERCLIP_INSTANCE_ID:-pagentos}"

instance_config() {
  echo "$PAPERCLIP_HOME/instances/$PAPERCLIP_INSTANCE_ID/config.json"
}

saved_port() {
  grep -oE '"port": *[0-9]+' "$(instance_config)" 2>/dev/null | head -n 1 | grep -oE '[0-9]+$' || true
}

PORT="${PORT:-$(saved_port)}"
export PORT="${PORT:-3100}"
URL="http://127.0.0.1:$PORT"
# Paperclip 与其启动的 Codex 使用独立登录，不触碰 ~/.codex（ADR-0004）
export CODEX_HOME="${PAGENT_CODEX_HOME:-$RUNTIME/codex-home}"
export PAPERCLIP_CODEX_AUTH_CACHE=false
export PAPERCLIP_TELEMETRY_DISABLED=1
export DO_NOT_TRACK=1
# 首次 onboard 后不自动打开浏览器
export PAPERCLIP_NO_BROWSER=true
export PAGENTOS_HOME="$ROOT"
# 固定、最小的 PATH：项目内 node 与 codex 链接 + 系统目录
export PATH="$RUNTIME/bin:$NODE_BIN:/usr/bin:/bin:/usr/sbin:/sbin"
# 不把 API 计费凭证带进 Paperclip 启动的 Agent（保持订阅认证）
unset OPENAI_API_KEY CODEX_API_KEY ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN
# 不把客户端配置带进服务器：Paperclip 会把环境中的 PAPERCLIP_API_URL 当作发给 Agent 的 API 地址
# （实测：该地址被端口转发占用时，Agent 的请求和运行令牌发到了另一个实例）；PAGENT_*（含 key）
# 会被 Agent 子进程继承。pagent 的源配置见 docs/deployment.md。
unset PAPERCLIP_API_URL PAPERCLIP_API_KEY
for v in $(compgen -e | grep '^PAGENT_' || true); do unset "$v"; done

require_install() {
  [ -x "$NODE_BIN/node" ] || { echo "missing Node: run scripts/install-node.sh" >&2; exit 1; }
  [ -x "$PAPERCLIP" ] || { echo "missing Paperclip: run scripts/paperclip.sh install" >&2; exit 1; }
}

# curl 退出码 7 表示连不上：端口空闲
port_free() {
  local rc=0
  curl -s -m 2 -o /dev/null "http://127.0.0.1:$1/" || rc=$?
  [ "$rc" -eq 7 ]
}

require_free_port() {
  port_free "$PORT" && return 0
  cat >&2 <<EOF
port $PORT on 127.0.0.1 is already in use (another program, another Paperclip, or a port forward).
Paperclip would silently move to the next free port, and pagent would keep talking to whatever holds $PORT.
Free the port, or use another one (saved in the instance config):
  PORT=<port> scripts/paperclip.sh start
  bin/pagent bootstrap --url http://127.0.0.1:<port>
EOF
  exit 1
}

# PORT 与实例配置不同时，写入实例配置，之后不带 PORT 启动也使用这个端口
persist_port() {
  local cfg
  cfg="$(instance_config)"
  [ -f "$cfg" ] && [ "$(saved_port)" != "$PORT" ] || return 0
  node -e '
    const fs = require("fs");
    const [file, port] = process.argv.slice(1);
    const cfg = JSON.parse(fs.readFileSync(file, "utf8"));
    cfg.server.port = Number(port);
    fs.writeFileSync(file, JSON.stringify(cfg, null, 2) + "\n");
  ' "$cfg" "$PORT"
  echo "saved port $PORT in $cfg" >&2
}

cmd_install() {
  [ -x "$NODE_BIN/node" ] || "$ROOT/scripts/install-node.sh"
  (cd "$DEPLOY" && npm ci --no-audit --no-fund --cache "$RUNTIME/npm-cache")
  # npm 11 默认跳过安装脚本；内嵌 PostgreSQL 需要这一步（只在包内创建相对符号链接）
  for pkg in "$DEPLOY"/node_modules/@embedded-postgres/*/; do
    [ -f "$pkg/scripts/hydrate-symlinks.js" ] && (cd "$pkg" && node scripts/hydrate-symlinks.js)
  done
  "$PAPERCLIP" --version
  cmd_link_codex
}

# Paperclip 依赖中固定版本的 Codex 原生二进制（版本由 deploy/paperclip/package-lock.json 决定，
# 与 Paperclip 自身测试的版本一致）。按 @openai/codex 包装脚本相同的规则解析平台包。
bundled_codex() {
  node -e '
    const path = require("path"), fs = require("fs");
    const server = path.join(process.argv[1], "node_modules/@paperclipai/server");
    const triples = { darwin: { arm64: "aarch64-apple-darwin", x64: "x86_64-apple-darwin" },
                      linux: { arm64: "aarch64-unknown-linux-musl", x64: "x86_64-unknown-linux-musl" } };
    const pkgs = { "aarch64-apple-darwin": "darwin-arm64", "x86_64-apple-darwin": "darwin-x64",
                   "aarch64-unknown-linux-musl": "linux-arm64", "x86_64-unknown-linux-musl": "linux-x64" };
    const triple = (triples[process.platform] || {})[process.arch];
    if (!triple) process.exit(1);
    const codexPkg = require.resolve("@openai/codex/package.json", { paths: [server] });
    const platPkg = require.resolve(`@openai/codex-${pkgs[triple]}/package.json`, { paths: [path.dirname(codexPkg)] });
    const bin = path.join(path.dirname(platPkg), "vendor", triple, "bin", "codex");
    if (!fs.existsSync(bin)) process.exit(1);
    console.log(bin);
  ' "$DEPLOY" 2>/dev/null
}

cmd_link_codex() {
  local src="${CODEX_BIN:-$(bundled_codex)}"
  [ -n "$src" ] && [ -x "$src" ] || { echo "codex binary not found: run scripts/paperclip.sh install, or set CODEX_BIN=/path/to/codex" >&2; exit 1; }
  mkdir -p "$RUNTIME/bin" "$CODEX_HOME"
  chmod 700 "$CODEX_HOME"
  ln -sfn "$src" "$RUNTIME/bin/codex"
  echo "linked $RUNTIME/bin/codex -> $src ($("$RUNTIME/bin/codex" --version))"
}

# 链接缺失或失效（例如指向已删除的目录）时，重新链接到固定版本。
ensure_codex_link() {
  if [ ! -x "$RUNTIME/bin/codex" ]; then
    echo "codex link missing or broken: $RUNTIME/bin/codex -> $(readlink "$RUNTIME/bin/codex" 2>/dev/null || echo none); relinking" >&2
    CODEX_BIN="" cmd_link_codex >&2
  fi
}

cmd_codex_login() {
  [ -x "$RUNTIME/bin/codex" ] || cmd_link_codex
  mkdir -p "$CODEX_HOME"
  chmod 700 "$CODEX_HOME"
  "$RUNTIME/bin/codex" login "$@"
  "$RUNTIME/bin/codex" login status
}

cmd_run() {
  require_install
  ensure_codex_link
  require_free_port
  mkdir -p "$PAPERCLIP_HOME" "$RUNTIME/logs"
  if [ ! -f "$(instance_config)" ]; then
    # 首次：onboard 读取 PORT 并写入实例配置
    exec "$PAPERCLIP" onboard --yes --no-install-service --data-dir "$PAPERCLIP_HOME"
  fi
  persist_port
  exec "$PAPERCLIP" run --data-dir "$PAPERCLIP_HOME" --instance "$PAPERCLIP_INSTANCE_ID"
}

cmd_start() {
  require_install
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "already running (pid $(cat "$PIDFILE"))"; return 0
  fi
  require_free_port
  mkdir -p "$RUNTIME/logs"
  nohup "$0" run >>"$LOGFILE" 2>&1 &
  echo $! >"$PIDFILE"
  for _ in $(seq 1 90); do
    if curl -fsS -m 2 "$URL/api/health" >/dev/null 2>&1; then echo "started (pid $(cat "$PIDFILE")) $URL"; return 0; fi
    sleep 2
  done
  echo "server did not become healthy; see $LOGFILE" >&2; exit 1
}

cmd_stop() {
  if [ ! -f "$PIDFILE" ]; then echo "not running (no pidfile)"; return 0; fi
  local pid; pid="$(cat "$PIDFILE")"
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM "$pid"
    for _ in $(seq 1 30); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  fi
  rm -f "$PIDFILE"
  echo "stopped"
}

# 立即做一次数据库备份（Paperclip 原生 db:backup）。--to 指定目录，例如外接硬盘或云盘同步目录。
cmd_backup() {
  require_install
  local dir=""
  if [ "${1:-}" = "--to" ]; then dir="${2:-}"; [ -n "$dir" ] || { echo "usage: backup [--to DIR]" >&2; exit 2; }; fi
  if [ -n "$dir" ]; then
    mkdir -p "$dir"
    "$PAPERCLIP" db:backup --data-dir "$PAPERCLIP_HOME" --dir "$dir" --json
  else
    "$PAPERCLIP" db:backup --data-dir "$PAPERCLIP_HOME" --json
  fi
}

# 恢复演练：新做一次备份，恢复到临时数据库，与运行中实例的 API 数据比对。不修改运行中的数据库。
cmd_restore_drill() {
  require_install
  local tmp file
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/pagentos-backup-drill.XXXXXX")"
  file="$("$PAPERCLIP" db:backup --data-dir "$PAPERCLIP_HOME" --dir "$tmp" --json | node -e '
    let s = ""; process.stdin.on("data", d => s += d).on("end", () => {
      const j = JSON.parse(s.slice(s.indexOf("{"), s.lastIndexOf("}") + 1)); console.log(j.backupFile || "");
    });')"
  [ -n "$file" ] && [ -f "$file" ] || { echo "backup failed (no file reported)" >&2; exit 1; }
  local rc=0
  node "$ROOT/scripts/restore-drill.mjs" "$file" "$URL" || rc=$?
  rm -f "$file" && rmdir "$tmp" 2>/dev/null || true
  return $rc
}

cmd_status() {
  if curl -fsS -m 3 "$URL/api/health"; then echo; else echo "Paperclip not reachable at $URL" >&2; exit 1; fi
}

cmd_env() {
  for v in PAPERCLIP_HOME PAPERCLIP_INSTANCE_ID PORT CODEX_HOME PAPERCLIP_CODEX_AUTH_CACHE PAPERCLIP_TELEMETRY_DISABLED PATH; do
    echo "$v=${!v}"
  done
}

case "${1:-}" in
  install) cmd_install ;;
  link-codex) cmd_link_codex ;;
  ensure-codex) ensure_codex_link; "$RUNTIME/bin/codex" --version ;;
  codex-login) shift; cmd_codex_login "$@" ;;
  run) cmd_run ;;
  start) cmd_start ;;
  stop) cmd_stop ;;
  status) cmd_status ;;
  backup) shift; cmd_backup "$@" ;;
  restore-drill) cmd_restore_drill ;;
  env) cmd_env ;;
  *) sed -n '2,17p' "$0"; exit 2 ;;
esac
