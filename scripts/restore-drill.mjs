// 恢复演练：把一个 Paperclip 备份恢复到临时的内嵌 PostgreSQL，并与运行中实例的 API 数据比对。
// 不连接、不修改运行中的数据库。由 scripts/paperclip.sh restore-drill 调用：
//   node scripts/restore-drill.mjs <backup.sql.gz> <paperclip-api-url>
// 复用上游实现：@paperclipai/db 的 runDatabaseRestore 与 embedded-postgres。
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { randomBytes } from "node:crypto";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const MODULES = path.join(ROOT, "deploy", "paperclip", "node_modules");
const load = (rel) => import(pathToFileURL(path.join(MODULES, rel)).href);
const { runDatabaseRestore } = await load("@paperclipai/db/dist/index.js");
const { default: EmbeddedPostgres } = await load("embedded-postgres/dist/index.js");

const [backupFile, apiUrl = "http://127.0.0.1:3100"] = process.argv.slice(2);
if (!backupFile || !fs.existsSync(backupFile)) {
  console.error("usage: node scripts/restore-drill.mjs <backup.sql.gz> [api-url]");
  process.exit(2);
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

async function liveCounts() {
  const get = async (p) => {
    const res = await fetch(`${apiUrl}/api${p}`);
    if (!res.ok) throw new Error(`GET ${p} -> HTTP ${res.status}`);
    return res.json();
  };
  const out = {};
  for (const company of await get("/companies")) {
    out[company.id] = {
      name: company.name,
      issues: (await get(`/companies/${company.id}/issues?limit=1000`)).length,
      agents: (await get(`/companies/${company.id}/agents`)).length,
      projects: (await get(`/companies/${company.id}/projects`)).length,
    };
  }
  return out;
}

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pagentos-restore-drill-"));
const port = await freePort();
const password = randomBytes(16).toString("hex");
const pg = new EmbeddedPostgres({
  databaseDir: path.join(tmp, "db"), port, user: "drill", password, persistent: false,
  onLog: () => {}, onError: () => {},
});
const report = { backupFile, restoredInto: `127.0.0.1:${port} (temporary)` };
let failed = false;
try {
  await pg.initialise();
  await pg.start();
  await pg.createDatabase("paperclip_drill");
  const started = Date.now();
  await runDatabaseRestore({ connectionString: `postgres://drill:${password}@127.0.0.1:${port}/paperclip_drill`, backupFile });
  report.restoreSeconds = (Date.now() - started) / 1000;

  const client = pg.getPgClient("paperclip_drill", "127.0.0.1");
  await client.connect();
  const count = async (sql) => (await client.query(sql)).rows;
  const restored = {};
  for (const row of await count("select id, name from companies")) restored[row.id] = { name: row.name };
  for (const [table, key] of [["issues", "issues"], ["agents", "agents"], ["projects", "projects"]]) {
    for (const row of await count(`select company_id, count(*)::int as n from ${table} group by company_id`)) {
      if (restored[row.company_id]) restored[row.company_id][key] = row.n;
    }
  }
  report.restoredTotals = {};
  for (const table of ["heartbeat_runs", "documents", "document_revisions", "issue_comments"]) {
    report.restoredTotals[table] = (await count(`select count(*)::int as n from ${table}`))[0].n;
  }
  await client.end();

  const live = await liveCounts();
  report.companies = Object.entries(live).map(([id, l]) => {
    const r = restored[id] ?? {};
    const match = ["issues", "agents", "projects"].every((k) => (r[k] ?? 0) === l[k]);
    if (!match) failed = true;
    return { name: l.name, live: { issues: l.issues, agents: l.agents, projects: l.projects },
             restored: { issues: r.issues ?? 0, agents: r.agents ?? 0, projects: r.projects ?? 0 }, match };
  });
  report.ok = !failed;
} catch (error) {
  failed = true;
  report.ok = false;
  report.error = String(error?.message ?? error);
} finally {
  await pg.stop().catch(() => {});
  // 只删除本脚本用 mkdtemp 创建的临时目录
  if (tmp.startsWith(os.tmpdir()) && path.basename(tmp).startsWith("pagentos-restore-drill-")) {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}
console.log(JSON.stringify(report, null, 2));
process.exit(failed ? 1 : 0);
