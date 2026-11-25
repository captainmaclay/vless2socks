import { expect, test, type APIRequestContext } from "@playwright/test";
import { TID } from "./helpers";

// «Общие VLESS-прокси Главного и Резервного» over the SANDBOX backend:
// settings "main_reserve_shared_vless" (GET/PUT /api/settings/main_reserve_shared_vless, default true, 422 non-bool,
// /api/state main_reserve_shared_vless, restored on /api/sandbox/reset); Main + Р1 sharing the same VLESS proxy in
// candidates without BRIDGE_TAKEN when enabled; UI toggles in ⚙ цепочек and ⚙ модов.
test.describe.configure({ mode: "serial" });

type N = { id: string; name: string; proto: string; problem?: string | null };
type H = { index: number; ref: string; type?: string | null };
type C = { id: string; name: string; system_tun?: boolean; reserve_node?: boolean; hops: H[] };
type S = {
  chains: C[];
  nodes: N[];
  reserve_chain?: string | null;
  main_reserve_shared_vless?: boolean;
  meta: { sandbox?: boolean; mode?: string };
};

const state = async (r: APIRequestContext) => (await (await r.get("/api/state")).json()) as S;
const chainOf = (s: S, cid: string) => s.chains.find((c) => c.id === cid)!;

let MAIN: string | null = null;
let R1 = "";

async function ensureVlessHop(request: APIRequestContext, cid: string): Promise<string | null> {
  const s = await state(request);
  const c = chainOf(s, cid);
  const existing = c.hops[0];
  if (existing) {
    const node = s.nodes.find((n) => n.id === existing.ref);
    if (node?.proto === "vless") return existing.ref;
  }
  const mode = c.hops.length ? "replace" : "insert";
  const cands: N[] = await (await request.get(`/api/chains/${cid}/candidates?index=0&mode=${mode}`)).json();
  const pick = cands.find((n) => n.proto === "vless" && !n.problem);
  if (!pick) return null;
  const r = mode === "insert"
    ? await request.post(`/api/chains/${cid}/hops`, { data: { index: 0, kind: "proxy", ref: pick.id } })
    : await request.put(`/api/chains/${cid}/hops/0`, { data: { kind: "proxy", ref: pick.id } });
  expect(r.status(), await r.text()).toBe(200);
  return pick.id;
}

test.beforeAll(async ({ request }) => {
  test.setTimeout(60_000);
  const s0 = await state(request);
  if (s0.meta.sandbox !== true || (s0.meta.mode && s0.meta.mode !== "sandbox"))
    throw new Error(`backend is not in sandbox mode: ${JSON.stringify(s0.meta)}`);
  await request.post("/api/sandbox/reset");
  await request.put("/api/settings/parallel_nodes", { data: { enabled: true } });
  await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: true } });
  MAIN = (await (await request.get("/api/settings/system_tun")).json()).chain ?? null;
  if (!MAIN) MAIN = (await (await request.put("/api/settings/system_tun", { data: { enabled: true } })).json()).chain ?? null;
  const s = await state(request);
  R1 = s.reserve_chain ?? "";
});

test.afterAll(async ({ request }) => {
  await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: true } });
  await request.post("/api/sandbox/reset");
});

test("settings main_reserve_shared_vless: default true, 422 on non-bool, toggle false/true, reflected in /api/state", async ({ request }) => {
  expect(await (await request.get("/api/settings/main_reserve_shared_vless")).json()).toEqual({ enabled: true });
  expect((await state(request)).main_reserve_shared_vless).toBe(true);
  for (const bad of [{ enabled: "yes" }, { enabled: 1 }, {}]) {
    const r = await request.put("/api/settings/main_reserve_shared_vless", { data: bad });
    expect(r.status(), JSON.stringify(bad)).toBe(422);
  }
  try {
    const off = await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: false } });
    expect(off.status()).toBe(200);
    expect(await off.json()).toEqual({ enabled: false });
    expect(await (await request.get("/api/settings/main_reserve_shared_vless")).json()).toEqual({ enabled: false });
    expect((await state(request)).main_reserve_shared_vless).toBe(false);

    const on = await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: true } });
    expect(on.status()).toBe(200);
    expect(await on.json()).toEqual({ enabled: true });
    expect(await (await request.get("/api/settings/main_reserve_shared_vless")).json()).toEqual({ enabled: true });
    expect((await state(request)).main_reserve_shared_vless).toBe(true);
  } finally {
    await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: true } });
  }
});

test("Main + Р1 share the same VLESS proxy in candidates without BRIDGE_TAKEN when enabled", async ({ request }) => {
  test.skip(!MAIN || !R1, "sandbox has no main node or reserve chain 1");
  await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: true } });
  const mainVless = await ensureVlessHop(request, MAIN!);
  test.skip(!mainVless, "sandbox has no VLESS hop on main node");

  const r1Chain = chainOf(await state(request), R1);
  const mode = r1Chain.hops.length ? "replace" : "insert";
  const cands: N[] = await (await request.get(`/api/chains/${R1}/candidates?index=0&mode=${mode}`)).json();
  const shared = cands.find((n) => n.id === mainVless);
  expect(shared, `main VLESS ${mainVless} missing from Р1 candidates`).toBeTruthy();
  expect(shared!.problem, `expected no BRIDGE_TAKEN problem for ${mainVless}`).toBeNull();

  // Assigning the same VLESS proxy to Р1 succeeds when enabled
  const assign = mode === "insert"
    ? await request.post(`/api/chains/${R1}/hops`, { data: { index: 0, kind: "proxy", ref: mainVless } })
    : await request.put(`/api/chains/${R1}/hops/0`, { data: { kind: "proxy", ref: mainVless } });
  expect(assign.status(), await assign.text()).toBe(200);
  expect(chainOf(await state(request), R1).hops[0]?.ref).toBe(mainVless);
});

test("chains ⚙: «Общие VLESS-прокси Главного и Резервного» switch -> PUT /api/settings/main_reserve_shared_vless and updates UI", async ({ page, request }) => {
  await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: true } });
  try {
    await page.goto("/");
    await page.getByTestId(TID.settings).click();
    const dlg = page.getByTestId(TID.settingsDlg);
    await expect(dlg).toBeVisible();
    const sec = dlg.getByTestId(TID.sharedVlessSection);
    await expect(sec).toBeVisible();
    await expect(sec).toHaveAttribute("data-on", "1");
    await expect(sec).toContainText("Общие VLESS-прокси Главного и Резервного");
    await expect(sec.getByTestId(TID.sharedVlessHint)).toBeVisible();
    const sw = sec.getByTestId(TID.sharedVlessSwitch);
    await expect(sw).toHaveAttribute("data-state", "checked");

    const putOff = page.waitForResponse((r) => r.url().endsWith("/api/settings/main_reserve_shared_vless") && r.request().method() === "PUT");
    await sw.click();
    expect(JSON.parse((await putOff).request().postData() ?? "{}")).toEqual({ enabled: false });
    await expect(sw).toHaveAttribute("data-state", "unchecked");
    await expect(sec).toHaveAttribute("data-on", "0");
    expect(await (await request.get("/api/settings/main_reserve_shared_vless")).json()).toEqual({ enabled: false });

    const putOn = page.waitForResponse((r) => r.url().endsWith("/api/settings/main_reserve_shared_vless") && r.request().method() === "PUT");
    await sw.click();
    expect(JSON.parse((await putOn).request().postData() ?? "{}")).toEqual({ enabled: true });
    await expect(sw).toHaveAttribute("data-state", "checked");
    await expect(sec).toHaveAttribute("data-on", "1");
    expect(await (await request.get("/api/settings/main_reserve_shared_vless")).json()).toEqual({ enabled: true });
  } finally {
    await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: true } });
  }
});

test("mods ⚙ «Цепочки»: «Общие VLESS-прокси Главного и Резервного» switch -> PUT /api/settings/main_reserve_shared_vless and updates UI", async ({ page, request }) => {
  await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: true } });
  try {
    await page.goto("/main#/mods/apps");
    await page.getByTestId("mods-menu-btn").click();
    const row = page.getByTestId("mods-menu").getByTestId(TID.modsSharedVlessRow);
    await expect(row).toBeVisible();
    await expect(row).toHaveAttribute("data-on", "1");
    await expect(row).toContainText("Общие VLESS-прокси Главного и Резервного");
    await expect(row.getByTestId(TID.modsSharedVlessHint)).toBeVisible();
    const sw = row.getByTestId(TID.modsSharedVless);
    await expect(sw).toHaveAttribute("data-state", "checked");

    const putOff = page.waitForResponse((r) => r.url().endsWith("/api/settings/main_reserve_shared_vless") && r.request().method() === "PUT");
    await sw.click();
    expect(JSON.parse((await putOff).request().postData() ?? "{}")).toEqual({ enabled: false });
    await expect(sw).toHaveAttribute("data-state", "unchecked");
    await expect(row).toHaveAttribute("data-on", "0");
    expect(await (await request.get("/api/settings/main_reserve_shared_vless")).json()).toEqual({ enabled: false });
  } finally {
    await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: true } });
  }
});

test("/api/sandbox/reset restores main_reserve_shared_vless to true", async ({ request }) => {
  await request.put("/api/settings/main_reserve_shared_vless", { data: { enabled: false } });
  expect(await (await request.get("/api/settings/main_reserve_shared_vless")).json()).toEqual({ enabled: false });
  expect((await request.post("/api/sandbox/reset")).ok()).toBe(true);
  expect(await (await request.get("/api/settings/main_reserve_shared_vless")).json()).toEqual({ enabled: true });
  expect((await state(request)).main_reserve_shared_vless).toBe(true);
});
