#!/usr/bin/env bash
# 管理宿主机安装的 Paperclip（Mac，ADR-0005、ADR-0008）。authenticated 模式，只监听 127.0.0.1。
#
#   scripts/paperclip.sh install            npm ci 固定版本，补齐内嵌 PostgreSQL 符号链接，链接 codex
#   scripts/paperclip.sh check-install      检查安装是否完整（版本、内嵌 PostgreSQL、codex），不完整时退出码非 0
#   scripts/paperclip.sh link-codex         把 Paperclip 依赖中固定版本的 codex 链接到 <数据目录>/bin/codex（CODEX_BIN 可覆盖）
#   scripts/paperclip.sh codex-login        为 Paperclip 单独登录 Codex（CODEX_HOME=<数据目录>/codex-home；用模型网关时不需要）
#   scripts/paperclip.sh run                前台运行（首次运行会先 onboard）
#   scripts/paperclip.sh start|stop         后台运行 / 停止（日志和 pid 在 <数据目录>/paperclip/）
#   scripts/paperclip.sh status             健康检查
#   scripts/paperclip.sh env                打印服务器使用的环境变量（不含密钥）
#
# 备份、恢复和迁移用 bin/pagentos backup / restore / drill（ADR-0008）。
#
# 状态在数据目录（PAGENTOS_DATA_DIR，默认 ~/pagentos-data）：Paperclip 实例在 paperclip/，Codex 在 bin/ 和
# codex-home/。仓库的 .runtime/ 只放可重建的东西（Node、npm 缓存）和本机凭证 pagentos.env。
#
# 端口：默认取实例配置中的端口（首次为 3100）。PORT=<端口> 启动时改用该端口并写入实例配置，
# 之后用 bin/pagentos apply --url http://127.0.0.1:<端口> 更新本机配置。
# 端口已被占用时拒绝启动：Paperclip 自己会悄悄换到下一个空闲端口，pagentos 就会连到占用者。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="$ROOT/.runtime"
DEPLOY="$ROOT/deploy/paperclip"
NODE_BIN="$RUNTIME/toolchain/node/bin"
PAPERCLIP="$DEPLOY/node_modules/.bin/paperclipai"

# 数据目录：环境变量 → .runtime/pagentos.env（bin/pagentos 写入；PAGENTOS_ENV_FILE 可覆盖，与 bin/pagentos 相同）
# → ~/pagentos-data
ENV_FILE="${PAGENTOS_ENV_FILE:-$RUNTIME/pagentos.env}"
saved_setting() { if [ -f "$ENV_FILE" ]; then sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; fi; }
DATA="${PAGENTOS_DATA_DIR:-$(saved_setting PAGENTOS_DATA_DIR)}"
DATA="${DATA:-$HOME/pagentos-data}"
case "$DATA/" in
  "$ROOT"/*) echo "data directory $DATA must be outside the checkout $ROOT" >&2; exit 1 ;;
esac

export PAPERCLIP_HOME="$DATA/paperclip"
export PAPERCLIP_INSTANCE_ID="pagentos"
# start/stop 的 pid 和服务器输出，跟着数据目录走
PIDFILE="$PAPERCLIP_HOME/paperclip.pid"
LOGFILE="$PAPERCLIP_HOME/paperclip.log"

instance_config() {
  echo "$PAPERCLIP_HOME/instances/$PAPERCLIP_INSTANCE_ID/config.json"
}

saved_port() {
  grep -oE '"port": *[0-9]+' "$(instance_config)" 2>/dev/null | head -n 1 | grep -oE '[0-9]+$' || true
}

PORT="${PORT:-$(saved_port)}"
export PORT="${PORT:-3100}"
URL="http://127.0.0.1:$PORT"
# authenticated + private，只监听回环地址。Assistant MCP 的地址绑定在 PAPERCLIP_PUBLIC_URL 上，浏览器和 Hermes
# 都用 localhost 访问；pagentos 用 127.0.0.1 访问 API（ADR-0008）
export PAPERCLIP_DEPLOYMENT_MODE=authenticated
export PAPERCLIP_DEPLOYMENT_EXPOSURE=private
export HOST=127.0.0.1
export PAPERCLIP_PUBLIC_URL="http://localhost:$PORT"
export PAPERCLIP_ALLOWED_HOSTNAMES=127.0.0.1
# Paperclip 与其启动的 Codex 使用独立登录，不触碰 ~/.codex（ADR-0004）
export CODEX_HOME="$DATA/codex-home"
export PAPERCLIP_CODEX_AUTH_CACHE=false
export PAPERCLIP_TELEMETRY_DISABLED=1
export DO_NOT_TRACK=1
# 首次 onboard 后不自动打开浏览器
export PAPERCLIP_NO_BROWSER=true
# 固定、最小的 PATH：项目内 node 与数据目录里的 codex + 系统目录
export PATH="$DATA/bin:$NODE_BIN:/usr/bin:/bin:/usr/sbin:/sbin"
# 不把 API 计费凭证带进 Paperclip 启动的代理（模型网关的 key 是 Paperclip secret）
unset OPENAI_API_KEY CODEX_API_KEY ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN
# 不把客户端配置带进服务器：Paperclip 会把环境中的 PAPERCLIP_API_URL 当作发给代理的 API 地址
# （实测：该地址被端口转发占用时，代理的请求和运行令牌发到了另一个实例）；PAGENTOS_*（含 board key）
# 会被代理子进程继承。
unset PAPERCLIP_API_URL PAPERCLIP_API_KEY
# PAPERCLIP_CONFIG 优先于 PAPERCLIP_HOME 和实例名：环境里带着别的值时，onboard 和 run 会用别处的配置
# （2026-12-31 在 Paperclip 镜像里实测：onboard 去写 /paperclip/instances/default/config.json）
unset PAPERCLIP_CONFIG
for v in $(compgen -e | grep -E '^PAGENTOS?_' || true); do unset "$v"; done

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
Paperclip would silently move to the next free port, and pagentos would keep talking to whatever holds $PORT.
Free the port, or use another one (saved in the instance config):
  PORT=<port> scripts/paperclip.sh start
  bin/pagentos apply --url http://127.0.0.1:<port>
EOF
  exit 1
}

# 把端口和部署模式写进实例配置：首次 onboard 用的是 quickstart 默认值（local_trusted），运行时靠上面的
# 环境变量覆盖；写进配置后，不经过本脚本直接运行 paperclipai 也不会回到 local_trusted
persist_config() {
  local cfg
  cfg="$(instance_config)"
  [ -f "$cfg" ] || return 0
  node -e '
    const fs = require("fs");
    const [file, port] = process.argv.slice(1);
    const cfg = JSON.parse(fs.readFileSync(file, "utf8"));
    const want = { deploymentMode: "authenticated", exposure: "private", bind: "loopback", host: "127.0.0.1", port: Number(port) };
    const publicBaseUrl = `http://localhost:${port}`;
    const changed = Object.entries(want).some(([k, v]) => cfg.server[k] !== v)
      || cfg.auth?.baseUrlMode !== "explicit" || cfg.auth?.publicBaseUrl !== publicBaseUrl;
    if (!changed) process.exit(0);
    Object.assign(cfg.server, want);
    cfg.auth = { ...(cfg.auth || {}), baseUrlMode: "explicit", publicBaseUrl };
    fs.writeFileSync(file, JSON.stringify(cfg, null, 2) + "\n");
    console.error(`saved authenticated mode and port ${port} in ${file}`);
  ' "$cfg" "$PORT"
}

# 安装是否完整：固定版本的 paperclipai、能运行的内嵌 PostgreSQL 和固定版本的 codex。
# 2026-12-01 在一台 Mac 上见过 node_modules 里的大文件被别的进程删掉（codex、内嵌 PostgreSQL 的 libicudata），
# 正在运行的服务器不受影响，重启时才失败。
cmd_check_install() {
  [ -x "$NODE_BIN/node" ] || { echo "missing Node: run scripts/install-node.sh" >&2; return 1; }
  [ -x "$PAPERCLIP" ] || { echo "missing Paperclip: run scripts/paperclip.sh install" >&2; return 1; }
  local want have pg codex
  want="$(node -p 'require(process.argv[1]).dependencies.paperclipai' "$DEPLOY/package.json")"
  have="$(node -p 'require(process.argv[1]).version' "$DEPLOY/node_modules/paperclipai/package.json" 2>/dev/null || true)"
  [ "$want" = "$have" ] || { echo "Paperclip ${have:-none} is installed, $want is pinned: run scripts/paperclip.sh install" >&2; return 1; }
  pg="$DEPLOY/node_modules/@embedded-postgres/$(node -p 'process.platform + "-" + process.arch')/native/bin/postgres"
  "$pg" --version >/dev/null 2>&1 || { echo "the embedded PostgreSQL does not run ($pg): run scripts/paperclip.sh install" >&2; return 1; }
  codex="$(bundled_codex)"
  [ -n "$codex" ] && "$codex" --version >/dev/null 2>&1 || { echo "the pinned codex is missing: run scripts/paperclip.sh install" >&2; return 1; }
  # codex 在 CODEX_HOME 还不存在时会在 stderr 打一条警告，这里只要版本号
  echo "Paperclip $have, $("$pg" --version 2>/dev/null), $("$codex" --version 2>/dev/null)"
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
  mkdir -p "$DATA/bin" "$CODEX_HOME"
  chmod 700 "$DATA" "$CODEX_HOME"
  ln -sfn "$src" "$DATA/bin/codex"
  echo "linked $DATA/bin/codex -> $src ($("$DATA/bin/codex" --version))"
}

# 链接缺失或失效（例如指向已删除的目录）时，重新链接到固定版本。
ensure_codex_link() {
  if [ ! -x "$DATA/bin/codex" ]; then
    echo "codex link missing or broken: $DATA/bin/codex -> $(readlink "$DATA/bin/codex" 2>/dev/null || echo none); relinking" >&2
    CODEX_BIN="" cmd_link_codex >&2
  fi
}

cmd_codex_login() {
  [ -x "$DATA/bin/codex" ] || cmd_link_codex
  mkdir -p "$CODEX_HOME"
  chmod 700 "$CODEX_HOME"
  "$DATA/bin/codex" login "$@"
  "$DATA/bin/codex" login status
}

cmd_run() {
  require_install
  ensure_codex_link
  require_free_port
  mkdir -p "$PAPERCLIP_HOME"
  chmod 700 "$DATA"
  if [ ! -f "$(instance_config)" ]; then
    # 首次：onboard 读取 PORT 并写入实例配置，随后启动服务器
    exec "$PAPERCLIP" onboard --yes --no-install-service --data-dir "$PAPERCLIP_HOME"
  fi
  persist_config
  exec "$PAPERCLIP" run --data-dir "$PAPERCLIP_HOME" --instance "$PAPERCLIP_INSTANCE_ID"
}

cmd_start() {
  require_install
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "already running (pid $(cat "$PIDFILE"))"; return 0
  fi
  require_free_port
  mkdir -p "$PAPERCLIP_HOME"
  chmod 700 "$DATA"
  # 上面已从环境中删掉 PAGENTOS_*：把选定的数据目录显式交给子进程
  nohup env PAGENTOS_DATA_DIR="$DATA" "$0" run >>"$LOGFILE" 2>&1 &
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

cmd_status() {
  if curl -fsS -m 3 "$URL/api/health"; then echo; else echo "Paperclip not reachable at $URL" >&2; exit 1; fi
}

cmd_env() {
  echo "PAGENTOS_DATA_DIR=$DATA"
  for v in PAPERCLIP_HOME PAPERCLIP_INSTANCE_ID PORT PAPERCLIP_DEPLOYMENT_MODE PAPERCLIP_PUBLIC_URL CODEX_HOME \
           PAPERCLIP_CODEX_AUTH_CACHE PAPERCLIP_TELEMETRY_DISABLED PATH; do
    echo "$v=${!v}"
  done
}

case "${1:-}" in
  install) cmd_install ;;
  check-install) cmd_check_install ;;
  link-codex) cmd_link_codex ;;
  ensure-codex) ensure_codex_link; "$DATA/bin/codex" --version ;;
  codex-login) shift; cmd_codex_login "$@" ;;
  run) cmd_run ;;
  start) cmd_start ;;
  stop) cmd_stop ;;
  status) cmd_status ;;
  env) cmd_env ;;
  *) sed -n '2,20p' "$0"; exit 2 ;;
esac
