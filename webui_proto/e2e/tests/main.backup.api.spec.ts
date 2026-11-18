import { createHash } from "node:crypto";
import { expect, test, type APIRequestContext, type APIResponse, type Page } from "@playwright/test";

/** API contract of the Бэкап tab (docs/main/api_backup.md) over the SANDBOX backend (main_ui/sandbox/backup.py:
 * demo password "demo", three demo snapshots, no files read or written): reply shapes, 404 / 409 / 422 codes,
 * the password never comes back, danger ops need their confirmation, SSE "backup" / "nodes.changed", sandbox reset.
 * Independent: only this tab's demo state is reset before each test. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/backup/sandbox", { data: { reset: true } })).ok()).toBe(true);
});

const DIR = "C:\\Users\\demo\\Documents\\VlessBackups";
const fp = (p: string) => {
  const d = createHash("sha256").update(p, "utf8").digest("hex");
  return `${d.slice(0, 4)} ${d.slice(4, 8)} ${d.slice(8, 12)} ${d.slice(12, 16)}`.toUpperCase();
};
const body = async (r: APIResponse) => (await r.json()) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
const get = async (request: APIRequestContext, path: string) => body(await request.get(`/api/main${path}`));
const hbak = (pwd: string | null, extra = "") =>
  Buffer.concat([Buffer.from([0x48, 0x42, 0x41, 0x4b, 0x01]), Buffer.from(pwd === null ? extra : `PWD:${pwd}\n${extra}`, "utf8")]).toString("base64");

async function sse(page: Page, names: string[]) {
  await page.goto("/api/main/meta");
  await page.evaluate((ns) => {
    const w = window as unknown as { __ev: [string, unknown][]; __es: EventSource };
    w.__ev = [];
    w.__es = new EventSource("/api/main/events");
    for (const n of ["host", ...ns]) w.__es.addEventListener(n, (e) => w.__ev.push([n, JSON.parse((e as MessageEvent).data)]));
  }, names);
  await expect.poll(() => events(page, "host")).not.toHaveLength(0);
}
const events = (page: Page, name: string) =>
  page.evaluate((n) => (window as unknown as { __ev: [string, unknown][] }).__ev.filter((e) => e[0] === n).map((e) => e[1]), name);

test("backup API: GET shape - exact BACKUP keys, fingerprint of the demo password, no password; fingerprint endpoint", async ({ request }) => {
  const b = await get(request, "/backup");
  const { ok: _ok, mock, ...rest } = b;
  expect(mock).toBe(true);
  expect(Object.keys(rest).sort()).toEqual(["auto_enabled", "default_dir", "dir", "fingerprint", "has_password",
    "interval_hours", "last_backup_time"]);
  expect(b).toMatchObject({ dir: DIR, default_dir: DIR, auto_enabled: false, interval_hours: 24, has_password: true,
    fingerprint: fp("demo"), last_backup_time: "2026-11-14 09:00:00" });
  expect(b.fingerprint).toMatch(/^[0-9A-F]{4}( [0-9A-F]{4}){3}$/);
  expect(JSON.stringify(b)).not.toContain('"demo"');
  // the pure fingerprint function (the front computes it itself, this is the fallback)
  expect(await body(await request.post("/api/main/backup/fingerprint", { data: { password: "Пароль-1" } })))
    .toEqual({ fingerprint: fp("Пароль-1") });
  expect(await body(await request.post("/api/main/backup/fingerprint", { data: { password: "  x  " } }))).toEqual({ fingerprint: fp("x") });
  expect(await body(await request.post("/api/main/backup/fingerprint", { data: {} }))).toEqual({ fingerprint: "" });
});

test("backup API: PATCH validation - 422 texts, nothing written on refusal; «1,5» hours accepted; 8760 ok, 8761 not", async ({ request }) => {
  for (const [data, text] of [
    [{}, "нечего менять"],
    [{ dir: "   " }, "Укажите папку для бэкапов"],
    [{ interval_hours: "abc" }, "Интервал - число часов больше 0"],
    [{ interval_hours: 0 }, "Интервал - число часов больше 0"],
    [{ interval_hours: -3 }, "Интервал - число часов больше 0"],
    [{ interval_hours: 8761 }, "Интервал - число часов больше 0"],
    [{ dir: "D:\\new", interval_hours: "x" }, "Интервал - число часов больше 0"],   // dir is fine, the interval is not
  ] as const) {
    const r = await request.patch("/api/main/backup", { data });
    expect(r.status(), JSON.stringify(data)).toBe(422);
    expect(JSON.stringify(await r.json())).toContain(text);
  }
  expect(await get(request, "/backup")).toMatchObject({ dir: DIR, interval_hours: 24 });   // nothing was written
  expect((await body(await request.patch("/api/main/backup", { data: { interval_hours: "1,5" } }))).interval_hours).toBe(1.5);
  expect((await body(await request.patch("/api/main/backup", { data: { interval_hours: 8760 } }))).interval_hours).toBe(8760);
  const all = await body(await request.patch("/api/main/backup", { data: { dir: " D:\\Snap ", auto_enabled: 1 } }));
  expect(all).toMatchObject({ dir: "D:\\Snap", auto_enabled: true, default_dir: DIR });
  expect(await get(request, "/backup")).toMatchObject({ dir: "D:\\Snap", auto_enabled: true, interval_hours: 8760 });
  // the list follows the saved folder: the demo snapshots stay in the old one
  expect((await get(request, "/backup/list")).items).toEqual([]);
  expect((await get(request, `/backup/list?dir=${encodeURIComponent(DIR)}`)).items).toHaveLength(3);
});

test("backup API: password - empty 422, new one -> fingerprint, never in any reply", async ({ request }) => {
  for (const data of [{}, { password: "" }, { password: "   " }]) {
    const r = await request.put("/api/main/backup/password", { data });
    expect(r.status(), JSON.stringify(data)).toBe(422);
    expect(JSON.stringify(await r.json())).toContain("Введите пароль перед сохранением");
  }
  const r = await body(await request.put("/api/main/backup/password", { data: { password: " S3cret-Пароль " } }));
  expect(r).toMatchObject({ has_password: true, fingerprint: fp("S3cret-Пароль") });
  expect(JSON.stringify(r)).not.toContain("S3cret");
  expect((await get(request, "/backup")).fingerprint).toBe(fp("S3cret-Пароль"));
  const ex = await request.post("/api/main/backup/export", { data: {} });
  expect(ex.ok()).toBe(true);
  for (const t of [JSON.stringify(await ex.json()), JSON.stringify(await get(request, "/backup/list"))]) expect(t).not.toContain("S3cret");
});

test("backup API: list - shape, newest first, ?dir= filter (case / trailing slash), unknown folder empty", async ({ request }) => {
  const l = await get(request, "/backup/list");
  expect(l.dir).toBe(DIR);
  expect(l.items.map((i: { filename: string }) => i.filename)).toEqual([
    "vless2socks_backup_20261114_090000.hbak", "vless2socks_backup_20261113_090000.hbak", "vless2socks_backup_20261112_090000.hbak"]);
  for (const i of l.items) {
    expect(Object.keys(i).sort()).toEqual(["filename", "modified", "path", "size_kb"]);
    expect(i.path).toBe(`${DIR}\\${i.filename}`);
    expect(typeof i.size_kb).toBe("number");
    expect(i.modified).toMatch(/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/);
  }
  expect((await get(request, `/backup/list?dir=${encodeURIComponent(DIR.toUpperCase() + "\\")}`)).items).toHaveLength(3);
  const other = await get(request, "/backup/list?dir=E%3A%5Cnope");
  expect(other).toMatchObject({ dir: "E:\\nope", items: [] });
  expect((await get(request, "/backup/list?dir=%20%20")).dir).toBe(DIR);              // blank -> the saved folder
});

test("backup API: export - to the saved / another folder, one-off password; restore of it needs that password", async ({ request }) => {
  const e1 = await body(await request.post("/api/main/backup/export", { data: {} }));
  expect(e1.filename).toMatch(/^vless2socks_backup_\d{8}_\d{6}\.hbak$/);
  expect(e1.path).toBe(`${DIR}\\${e1.filename}`);
  expect((await get(request, "/backup")).last_backup_time).toBe(e1.last_backup_time);
  expect((await get(request, "/backup/list")).items[0].filename).toBe(e1.filename);
  const e2 = await body(await request.post("/api/main/backup/export", { data: { dir: "D:\\Other", password: "once" } }));
  expect(e2.path).toBe(`D:\\Other\\${e2.filename}`);
  expect(e2.filename).not.toBe(e1.filename);
  expect((await get(request, "/backup/list")).items).toHaveLength(4);                    // the saved folder: 3 demo + e1
  expect((await get(request, "/backup/list?dir=D%3A%5COther")).items.map((i: { filename: string }) => i.filename)).toEqual([e2.filename]);
  expect((await get(request, "/backup")).fingerprint).toBe(fp("demo"));                   // the one-off one is not saved
  // restore of e2: the saved password does not open it, the one-off one does
  const bad = await request.post("/api/main/backup/restore", { data: { path: e2.path } });
  expect(bad.status()).toBe(409);
  expect((await bad.json()).detail).toMatchObject({ code: "bad_password" });
  expect(JSON.stringify(await bad.json())).toContain("Неверный мастер-пароль");
  const good = await body(await request.post("/api/main/backup/restore", { data: { path: e2.path, password: "once" } }));
  expect(good).toMatchObject({ warnings: [], mock: true });
  expect(good.count).toBeGreaterThan(0);
});

test("backup API: restore errors - 422 no path, 404 unknown file (code not_found), path match ignores case", async ({ request }) => {
  for (const data of [{}, { path: "" }, { path: "   " }]) expect((await request.post("/api/main/backup/restore", { data })).status()).toBe(422);
  const nf = await request.post("/api/main/backup/restore", { data: { path: `${DIR}\\nope.hbak` } });
  expect(nf.status()).toBe(404);
  expect((await nf.json()).detail).toMatchObject({ code: "not_found" });
  const ok = await body(await request.post("/api/main/backup/restore",
    { data: { path: `${DIR.toLowerCase()}\\VLESS2SOCKS_BACKUP_20261112_090000.HBAK` } }));
  expect(ok).toMatchObject({ count: 8, warnings: [] });
  const wrong = await request.post("/api/main/backup/restore", { data: { path: `${DIR}\\vless2socks_backup_20261112_090000.hbak`, password: "x" } });
  expect((await wrong.json()).detail.code).toBe("bad_password");
});

test("backup API: restore_upload - bad base64 / empty 422, not HBAK -> bad_password (magic), PWD marker checked", async ({ request }) => {
  const up = (data: Record<string, unknown>) => request.post("/api/main/backup/restore_upload", { data });
  for (const data of [{ filename: "a.hbak", data_b64: "@@not base64@@" }, { filename: "a.hbak", data_b64: "" }, { filename: "a.hbak" }]) {
    const r = await up(data);
    expect(r.status(), JSON.stringify(data)).toBe(422);
  }
  const magic = await up({ filename: "a.hbak", data_b64: Buffer.from("PK\x03\x04 zip").toString("base64") });
  expect(magic.status()).toBe(409);
  expect((await magic.json()).detail.code).toBe("bad_password");
  expect(JSON.stringify(await magic.json())).toContain("Invalid magic header");
  // a real .hbak (no marker) is always "wrong password" for the mock
  expect((await (await up({ filename: "real.hbak", data_b64: hbak(null, "\x00\x01ciphertext") })).json()).detail.code).toBe("bad_password");
  expect((await up({ filename: "a.hbak", data_b64: hbak("other") })).status()).toBe(409);
  const ok = await body(await up({ filename: "a.hbak", data_b64: hbak("demo") }));        // the saved password
  expect(ok).toMatchObject({ warnings: [], mock: true });
  expect(ok.count).toBeGreaterThan(0);
  expect((await up({ filename: "../../evil.hbak", data_b64: hbak("p2"), password: "p2" })).ok()).toBe(true); // explicit one
});

test("backup API: wipe - only the exact word DELETE; then no password: export / restore 409 need_password", async ({ request }) => {
  for (const data of [{}, { confirm: "delete" }, { confirm: true }, { confirm: "DELETE " }, { confirm: "yes" }]) {
    const r = await request.post("/api/main/backup/wipe", { data });
    expect(r.status(), JSON.stringify(data)).toBe(422);
    expect(JSON.stringify(await r.json())).toContain("DELETE");
  }
  expect((await get(request, "/backup")).has_password).toBe(true);                      // nothing happened
  const w = await body(await request.post("/api/main/backup/wipe", { data: { confirm: "DELETE" } }));
  expect(w).toMatchObject({ wiped: true, has_password: false, fingerprint: "", dir: DIR });
  for (const [path, data] of [["/backup/export", {}], ["/backup/restore", { path: `${DIR}\\vless2socks_backup_20261112_090000.hbak` }]] as const) {
    const r = await request.post(`/api/main${path}`, { data });
    expect(r.status(), path).toBe(409);
    expect((await r.json()).detail, path).toMatchObject({ code: "need_password" });
  }
  // a one-off password still exports; the old snapshot opens with its own password
  expect((await request.post("/api/main/backup/export", { data: { password: "tmp" } })).ok()).toBe(true);
  expect((await request.post("/api/main/backup/restore",
    { data: { path: `${DIR}\\vless2socks_backup_20261112_090000.hbak`, password: "demo" } })).ok()).toBe(true);
  expect((await get(request, "/backup")).has_password).toBe(false);
});

test("backup API: SSE - exported / restored + nodes.changed / wiped + factory_reset; «changed» from the poller", async ({ page, request }) => {
  await sse(page, ["backup", "nodes.changed"]);
  await page.waitForTimeout(3500);                                // the backup poller (3 s) took its first look
  const ex = await body(await request.post("/api/main/backup/export", { data: {} }));
  await expect.poll(() => events(page, "backup")).toContainEqual({ event: "exported", path: ex.path });
  await request.post("/api/main/backup/restore", { data: { path: ex.path } });
  await expect.poll(async () => (await events(page, "backup") as { event: string; count?: number }[])
    .some((e) => e.event === "restored" && (e.count ?? 0) > 0)).toBe(true);
  await expect.poll(() => events(page, "nodes.changed")).toContainEqual({ reason: "backup_restored" });
  // a change the backend did not make itself (auto-backup / Tk): the poller notices the new folder
  await request.patch("/api/main/backup", { data: { dir: "D:\\Polled" } });
  await expect.poll(async () => (await events(page, "backup") as { event: string; dir?: string }[])
    .some((e) => e.event === "changed" && e.dir === "D:\\Polled"), { timeout: 10_000 }).toBe(true);
  await request.post("/api/main/backup/wipe", { data: { confirm: "DELETE" } });
  await expect.poll(() => events(page, "backup")).toContainEqual({ event: "wiped" });
  await expect.poll(() => events(page, "nodes.changed")).toContainEqual({ reason: "factory_reset" });
  // refused calls emit nothing
  const n = (await events(page, "backup")).filter((e) => (e as { event: string }).event === "wiped").length;
  await request.post("/api/main/backup/wipe", { data: { confirm: "no" } });
  await page.waitForTimeout(500);
  expect((await events(page, "backup")).filter((e) => (e as { event: string }).event === "wiped")).toHaveLength(n);
});

test("backup API: sandbox control - reset brings back the demo state of this tab only; reset:false changes nothing", async ({ request }) => {
  const nodes0 = (await get(request, "/nodes")).nodes.length;
  await request.put("/api/main/localization", { data: { lang: "en" } });                  // another tab's state
  await request.patch("/api/main/backup", { data: { dir: "D:\\X", auto_enabled: true, interval_hours: 2 } });
  await request.post("/api/main/backup/export", { data: { dir: "D:\\X" } });
  await request.post("/api/main/backup/wipe", { data: { confirm: "DELETE" } });
  const keep = await body(await request.post("/api/main/backup/sandbox", { data: {} }));
  expect(keep).toMatchObject({ dir: "D:\\X", has_password: false, mock: true });
  const r = await body(await request.post("/api/main/backup/sandbox", { data: { reset: true } }));
  expect(r).toMatchObject({ dir: DIR, auto_enabled: false, interval_hours: 24, has_password: true, fingerprint: fp("demo"),
    last_backup_time: "2026-11-14 09:00:00" });
  expect((await get(request, "/backup/list")).items).toHaveLength(3);
  expect((await get(request, "/backup/list?dir=D%3A%5CX")).items).toEqual([]);
  expect((await get(request, "/localization")).lang).toBe("en");                          // untouched
  expect((await get(request, "/nodes")).nodes).toHaveLength(nodes0);
  await request.put("/api/main/localization", { data: { lang: "ru" } });
});
