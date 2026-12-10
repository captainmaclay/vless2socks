import { expect, test } from "@playwright/test";

/** API of the web section of mod "profiles" (/api/main/mod/profiles/...) over the SANDBOX backend. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const B = "/api/main/mod/profiles";

test("modprofiles api: state shape, mock flag, no secrets", async ({ request }) => {
  const d = await (await request.get(`${B}/state`)).json();
  expect(d.mock).toBe(true);
  expect(d.live).toBe(true);
  expect(d.rows.map((r: { id: number }) => r.id)).toEqual([1, 2, 3, 4]);
  expect(d.buttons).toEqual(["wslcli", "cli", "gui"]);
  expect(d.retired).toEqual([{ id: 7, state: "stuck", n: 1 }]);
  const r1 = d.rows[0];
  for (const k of ["sid", "logical", "port", "node_sid", "dot", "installed", "agy", "menu", "bridge", "ip_confirmed"]) expect(r1).toHaveProperty(k);
  expect(JSON.stringify(d)).not.toMatch(/vless:\/\/|password|private/i);
  const meta = await (await request.get("/api/main/meta")).json();
  expect(meta.tabs).toContain("mod_profiles");
});

test("modprofiles api: edits and validation (422 / 404 / 409 with codes)", async ({ request }) => {
  expect((await request.patch(`${B}/2`, { data: { name: "  X  " } })).ok()).toBe(true);
  expect((await request.patch(`${B}/2`, { data: { logical: "0" } })).status()).toBe(422);
  expect((await request.patch(`${B}/2`, { data: { manual_ip: "nope" } })).status()).toBe(422);
  expect((await request.patch(`${B}/2`, { data: {} })).status()).toBe(422);
  expect((await request.patch(`${B}/abc`, { data: { name: "x" } })).status()).toBe(422);
  const gone = await request.patch(`${B}/99`, { data: { name: "x" } });
  expect(gone.status()).toBe(409);
  expect((await gone.json()).detail.code).toBe("no_profile");
  expect((await request.post(`${B}/1/launch`, { data: { kind: "rm" } })).status()).toBe(422);
  expect((await request.post(`${B}/3/launch`, { data: { kind: "chrome" } })).status()).toBe(409);
  const run = await request.post(`${B}/4/unpin`);
  expect(run.status()).toBe(409);
  expect((await run.json()).detail.code).toBe("running");
  expect((await request.post(`${B}/1/pin`, { data: { port: 1103 } })).status()).toBe(409);       // already pinned
  expect((await request.post(`${B}/3/pin`, { data: { port: 1081 } })).status()).toBe(409);       // taken
  expect((await request.post(`${B}/3/pin`, { data: { port: 1103 } })).ok()).toBe(true);
  expect((await request.get(`${B}/jobs/nope`)).status()).toBe(404);
  expect((await request.put(`${B}/order`, { data: { ids: "x" } })).status()).toBe(422);
  expect((await request.put(`${B}/view`, { data: {} })).status()).toBe(422);
  const d = await (await request.get(`${B}/state`)).json();
  expect(d.rows.find((r: { id: number }) => r.id === 2).name).toBe("X");
  expect(d.rows.find((r: { id: number }) => r.id === 3).port).toBe(1103);
});

test("modprofiles api: prompts, candidates, names, jobs, launches recorded only", async ({ request }) => {
  const c = await (await request.get(`${B}/candidates`)).json();
  expect(c.nodes.map((n: { port: number }) => n.port)).toEqual([1103, 1104, 1105]);
  const rp = await (await request.get(`${B}/1/repin?port=1103&now=01.01.2026 10:00`)).json();
  expect(rp.prompt).toContain("Proxy-23");
  expect(rp.now).toBe("01.01.2026 10:00");
  expect((await request.get(`${B}/1/repin?port=1`)).status()).toBe(404);
  const ip = await (await request.post(`${B}/1/install_prompt`, { data: { components: ["chrome", "claude_win", "agy"], now: "09.12.2026 10:36" } })).json();
  expect(ip.ready).toBe(true);
  expect(ip.components).toEqual(["claude_win", "agy", "chrome"]);
  expect(ip.labels).toEqual(["Claude-Win", "agy", "Chrome"]);
  expect(ip.prompt).toContain("Claude-Win");
  expect(ip.prompt).toContain("agy");
  expect(ip.prompt).toContain("Chrome");
  expect(ip.prompt).not.toContain("Claude-Gui-wsl");
  const ipUnpinned = await (await request.post(`${B}/3/install_prompt`, { data: { components: ["claude_gui_wsl", "claude_cli_wsl"] } })).json();
  expect(ipUnpinned.ready).toBe(false);
  expect(ipUnpinned.prompt).toContain("ВЫБЕРИТЕ SystemProxy");
  const ipPicked = await (await request.post(`${B}/3/install_prompt`, { data: { components: ["claude_gui_wsl"], port: 1103 } })).json();
  expect(ipPicked.ready).toBe(true);
  expect(ipPicked.prompt).toContain("Proxy-23");
  expect((await request.post(`${B}/1/install_prompt`, { data: { components: [] } })).status()).toBe(422);
  expect((await request.post(`${B}/1/install_prompt`, { data: { components: ["nope"] } })).status()).toBe(422);
  expect((await request.post(`${B}/3/install_prompt`, { data: { components: ["agy"], port: 1 } })).status()).toBe(404);
  const del = await (await request.post(`${B}/delete_prompt`, { data: { ids: [1, 3] } })).json();
  expect(del.head).toContain("2 профиля");
  expect((await request.post(`${B}/delete_prompt`, { data: { ids: [] } })).status()).toBe(422);
  const n = await (await request.get(`${B}/1/names`)).json();
  expect(n.lines[0]).toEqual({ label: "Служебное название (неизменное)", value: "Profile-1" });
  const job = (await (await request.post(`${B}/wsl_restart`)).json()).job;
  expect((await (await request.get(`${B}/jobs/${job.id}`)).json()).job.result).toEqual(["WSL перезапущен (песочница)"]);
  expect((await request.post(`${B}/wsl_gui/update`, { data: { ids: [2] } })).status()).toBe(422);
  expect((await (await request.post(`${B}/wsl_gui/confirm`, { data: { ids: [1, 4] } })).json()).ok_to_run).toBe(true);
  expect((await request.post(`${B}/1/launch`, { data: { kind: "gui" } })).ok()).toBe(true);
  expect((await (await request.get(`${B}/_sandbox`)).json()).launched).toEqual([{ id: 1, kind: "gui" }]);
  // reset drops the section's demo state too
  await request.post("/api/main/sandbox/reset");
  expect((await (await request.get(`${B}/_sandbox`)).json()).launched).toEqual([]);
});
