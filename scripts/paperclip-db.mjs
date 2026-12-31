// Paperclip 数据库的备份、恢复与演练（ADR-0008），由 bin/pagentos backup / restore / drill 调用：
//   node scripts/paperclip-db.mjs stats   <实例目录>                  运行中实例的数据量与活动运行数
//   node scripts/paperclip-db.mjs backup  <实例目录> <输出目录>        立即备份运行中实例的数据库
//   node scripts/paperclip-db.mjs restore <备份.sql.gz> <db 目录>      在新的 db 目录初始化内嵌 PostgreSQL 并恢复
//   node scripts/paperclip-db.mjs drill   <备份.sql.gz>               恢复到临时目录和临时端口，输出数据量后删除
// 每个命令在 stdout 输出一个 JSON，失败时退出码为 1。
//
// 复用上游实现：@paperclipai/db 的 runDatabaseBackup / runDatabaseRestore（paperclipai db:backup 背后的代码）
// 与 embedded-postgres，参数与 Paperclip 自己的 CLI 相同（用户、密码、initdb 参数）。
// 不用 paperclipai db:backup 命令：它只读实例配置里的端口；配置的端口被占用时服务器会换到下一个空闲端口，
// db:backup 就会连到别的实例并备份它的数据库（2026-12-01 实测）。这里从 postmaster.pid 读实际端口，并确认它属于
// 本实例的数据目录。
//
// 两种运行方式：
// - 宿主机安装：用本仓库安装的 Node 和 deploy/paperclip/node_modules 里构建好的 @paperclipai/db（dist）。
// - Docker 部署（#42）：开发机的宿主机跑不了 Node 24，bin/pagentos 用 docker exec / docker run 在官方镜像里运行
//   本脚本（从 stdin 读入），PAGENTOS_PAPERCLIP_DB=/app/packages/db。镜像里的 @paperclipai/db 是源码（src/*.ts），
//   由 node --import tsx 加载（tsx 是镜像里这个包自己的依赖）。
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { randomBytes } from "node:crypto";
import { fileURLToPath, pathToFileURL } from "node:url";

const DB_PACKAGE = process.env.PAGENTOS_PAPERCLIP_DB || path.join(
  path.resolve(path.dirname(fileURLToPath(import.meta.url)), ".."), "deploy", "paperclip", "node_modules", "@paperclipai", "db");
const DB_ENTRY = ["dist/index.js", "src/index.ts"].map((rel) => path.join(DB_PACKAGE, rel)).find((p) => fs.existsSync(p));
if (!DB_ENTRY) throw new Error(`no @paperclipai/db at ${DB_PACKAGE} (neither dist/index.js nor src/index.ts)`);
// embedded-postgres 和 postgres 按 @paperclipai/db 自己的位置解析，和 Node 在这个包里 require 它们时找到的是同一份：
// 2026.1117.0 装在 node_modules 顶层；2026.12 起的版本把它们打包在 @paperclipai/db/node_modules 里（bundleDependencies）
const fromDb = createRequire(path.join(DB_PACKAGE, "package.json"));
const loadFromDb = (name) => import(pathToFileURL(fromDb.resolve(name)).href);
const { runDatabaseBackup, runDatabaseRestore } = await import(pathToFileURL(DB_ENTRY).href);
const { default: EmbeddedPostgres } = await loadFromDb("embedded-postgres");
const { default: postgres } = await loadFromDb("postgres");

// 比对用的表。heartbeat_runs 也算在内：备份期间有代理运行时，仓库和数据库可能不一致
const TABLES = ["companies", "agents", "projects", "issues", "issue_comments", "documents", "company_secrets", "heartbeat_runs"];
// Paperclip 自己判断"还有运行没结束"用的状态（scheduled_retry 是等着自动重试的运行，到时间就会开始）
const ACTIVE_RUN_STATUSES = ["queued", "running", "scheduled_retry"];
// 与 Paperclip 的内嵌 PostgreSQL 相同
const PG_USER = "paperclip";
const PG_PASSWORD = "paperclip";
const INITDB_FLAGS = ["--encoding=UTF8", "--locale=C", "--lc-messages=C"];

class Refusal extends Error {}

function fail(message) {
  throw new Refusal(message);
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function alive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return error.code === "EPERM";
  }
}

// 运行中实例的数据库连接：数据目录来自实例配置，端口来自 postmaster.pid。
// Docker 部署的配置全在环境变量里，实例目录没有 config.json，内嵌 PostgreSQL 在默认位置 <实例目录>/db
function runningConnection(instanceDir) {
  const configFile = path.join(instanceDir, "config.json");
  let dbDir;
  if (fs.existsSync(configFile)) {
    const database = JSON.parse(fs.readFileSync(configFile, "utf8")).database ?? {};
    if (database.mode !== "embedded-postgres") fail(`database mode ${database.mode} is not supported: only the embedded PostgreSQL`);
    dbDir = database.embeddedPostgresDataDir;
  } else if (fs.existsSync(path.join(instanceDir, "db", "PG_VERSION"))) {
    dbDir = path.join(instanceDir, "db");
  } else {
    fail(`no Paperclip instance at ${instanceDir} (missing config.json)`);
  }
  const pidFile = path.join(dbDir, "postmaster.pid");
  if (!fs.existsSync(pidFile)) fail(`Paperclip's database is not running (no ${pidFile}): start Paperclip first`);
  const [pid, dataDir, , port, , , , status] = fs.readFileSync(pidFile, "utf8").split("\n").map((s) => s.trim());
  if (!alive(Number(pid))) fail(`stale ${pidFile} (process ${pid} is gone): start Paperclip first`);
  if (fs.realpathSync(dataDir) !== fs.realpathSync(dbDir)) fail(`${pidFile} belongs to ${dataDir}, not ${dbDir}`);
  if (!/^\d+$/.test(port)) fail(`no port in ${pidFile}`);
  if (status && status !== "ready") fail(`Paperclip's database is ${status}, not ready: try again in a moment`);
  return `postgres://${PG_USER}:${PG_PASSWORD}@127.0.0.1:${port}/paperclip`;
}

async function stats(connectionString) {
  const sql = postgres(connectionString, { max: 1, connect_timeout: 10, onnotice: () => {} });
  try {
    const counts = {};
    for (const table of TABLES) {
      const [{ present }] = await sql`select to_regclass(${`public.${table}`}) is not null as present`;
      // 表名来自上面的常量
      counts[table] = present ? (await sql.unsafe(`select count(*)::int as n from public."${table}"`))[0].n : null;
    }
    const activeRuns = counts.heartbeat_runs === null ? 0
      : (await sql`select count(*)::int as n from heartbeat_runs where status in ${sql(ACTIVE_RUN_STATUSES)}`)[0].n;
    // 拒绝备份时告诉用户是哪些运行：暂停的代理排着队的运行不会自己开始（2026-12-31 在 2026.1221.0 上遇到）
    const activeRunDetails = activeRuns === 0 ? [] : await sql`
      select r.status, a.name as agent, a.status as "agentStatus" from heartbeat_runs r
      left join agents a on a.id = r.agent_id where r.status in ${sql(ACTIVE_RUN_STATUSES)} order by r.created_at limit 5`;
    return { counts, activeRuns, activeRunDetails };
  } finally {
    await sql.end();
  }
}

async function backup(instanceDir, outDir) {
  const connectionString = runningConnection(instanceDir);
  fs.mkdirSync(outDir, { recursive: true, mode: 0o700 });
  // 固定用 JavaScript 引擎：pg_dump 的输出要用 psql 恢复，新机器上不一定有 psql；JavaScript 格式的备份可以只用
  // 本仓库安装的 Node 恢复。输出目录是新建的，保留策略不会删到别的文件
  const result = await runDatabaseBackup({
    connectionString, backupDir: outDir, backupEngine: "javascript", filenamePrefix: "paperclip",
    retention: { dailyDays: 36500, weeklyWeeks: 0, monthlyMonths: 0 },
  });
  return { backupFile: result.backupFile, sizeBytes: result.sizeBytes };
}

// 在空的 dbDir 初始化 PostgreSQL 集群，恢复备份，返回恢复后的数据量。persistent=false 时停止后删除数据目录
async function restoreInto(backupFile, dbDir, { user, password, persistent }) {
  if (!fs.existsSync(backupFile)) fail(`backup file ${backupFile} does not exist`);
  if (fs.existsSync(dbDir) && fs.readdirSync(dbDir).length > 0) fail(`${dbDir} is not empty: refusing to restore over a database`);
  // Docker 部署恢复到新数据卷时，实例目录还不存在
  fs.mkdirSync(path.dirname(dbDir), { recursive: true, mode: 0o700 });
  const port = await freePort();
  const pg = new EmbeddedPostgres({
    databaseDir: dbDir, user, password, port, persistent, initdbFlags: INITDB_FLAGS, onLog: () => {}, onError: () => {},
  });
  await pg.initialise();
  await pg.start();
  try {
    await pg.createDatabase("paperclip");
    const connectionString = `postgres://${user}:${password}@127.0.0.1:${port}/paperclip`;
    const started = Date.now();
    await runDatabaseRestore({ connectionString, backupFile });
    const restoreSeconds = (Date.now() - started) / 1000;
    return { ...(await stats(connectionString)), restoreSeconds };
  } finally {
    await pg.stop();
  }
}

async function drill(backupFile) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pagentos-drill-db-"));
  try {
    // 临时集群用随机密码，只监听 127.0.0.1 的临时端口，不接触运行中的实例
    return await restoreInto(backupFile, path.join(tmp, "db"),
      { user: "drill", password: randomBytes(16).toString("hex"), persistent: false });
  } finally {
    // 只删除本脚本用 mkdtemp 创建的目录
    if (path.dirname(tmp) === os.tmpdir() && path.basename(tmp).startsWith("pagentos-drill-db-")) {
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  }
}

const USAGE = "usage: paperclip-db.mjs stats <instance-dir> | backup <instance-dir> <out-dir> | "
  + "restore <backup.sql.gz> <db-dir> | drill <backup.sql.gz>";

async function main([command, ...args]) {
  const need = { stats: 1, backup: 2, restore: 2, drill: 1 }[command];
  if (!need || args.length !== need) fail(USAGE);
  const abs = args.map((a) => path.resolve(a));
  switch (command) {
    case "stats": return stats(runningConnection(abs[0]));
    case "backup": return backup(abs[0], abs[1]);
    case "restore": return restoreInto(abs[0], abs[1], { user: PG_USER, password: PG_PASSWORD, persistent: true });
    case "drill": return drill(abs[0]);
  }
}

try {
  console.log(JSON.stringify({ ok: true, ...(await main(process.argv.slice(2))) }));
  process.exit(0);
} catch (error) {
  const message = String(error?.message ?? error);
  console.log(JSON.stringify({ ok: false, error: { type: error instanceof Refusal ? "Refusal" : "Error", message } }));
  process.exit(1);
}
