import { expect, test, type APIRequestContext } from "@playwright/test";
import { TID } from "./helpers";

// «Разрешить USB-тетеринг / PdaNet для TUN» over the SANDBOX backend:
// settings "tun_allow_tethering_adapters" (GET/PUT /api/settings/tun_allow_tethering_adapters, default false,
// 422 on non-bool, /api/state tun_allow_tethering_adapters, restored to false on /api/sandbox/reset);
// UI toggle inside Chains ⚙ -> «Расширенные настройки».
test.describe.configure({ mode: "serial" });

type S = {
  tun_allow_tethering_adapters?: boolean;
  meta: { sandbox?: boolean; mode?: string };
};

const state = async (r: APIRequestContext) => (await (await r.get("/api/state")).json()) as S;

test.beforeAll(async ({ request }) => {
  test.setTimeout(60_000);
  const s0 = await state(request);
  if (s0.meta.sandbox !== true || (s0.meta.mode && s0.meta.mode !== "sandbox"))
    throw new Error(`backend is not in sandbox mode: ${JSON.stringify(s0.meta)}`);
  await request.post("/api/sandbox/reset");
});

test.afterAll(async ({ request }) => {
  await request.put("/api/settings/tun_allow_tethering_adapters", { data: { enabled: false } });
  await request.post("/api/sandbox/reset");
});

test("settings tun_allow_tethering_adapters: default false, 422 on non-bool, toggle true/false, reflected in /api/state", async ({ request }) => {
  expect(await (await request.get("/api/settings/tun_allow_tethering_adapters")).json()).toEqual({ enabled: false });
  expect((await state(request)).tun_allow_tethering_adapters).toBe(false);

  for (const bad of [{ enabled: "yes" }, { enabled: 1 }, {}]) {
    const r = await request.put("/api/settings/tun_allow_tethering_adapters", { data: bad });
    expect(r.status(), JSON.stringify(bad)).toBe(422);
  }

  try {
    const on = await request.put("/api/settings/tun_allow_tethering_adapters", { data: { enabled: true } });
    expect(on.status()).toBe(200);
    expect(await on.json()).toEqual({ enabled: true });
    expect(await (await request.get("/api/settings/tun_allow_tethering_adapters")).json()).toEqual({ enabled: true });
    expect((await state(request)).tun_allow_tethering_adapters).toBe(true);

    const off = await request.put("/api/settings/tun_allow_tethering_adapters", { data: { enabled: false } });
    expect(off.status()).toBe(200);
    expect(await off.json()).toEqual({ enabled: false });
    expect(await (await request.get("/api/settings/tun_allow_tethering_adapters")).json()).toEqual({ enabled: false });
    expect((await state(request)).tun_allow_tethering_adapters).toBe(false);
  } finally {
    await request.put("/api/settings/tun_allow_tethering_adapters", { data: { enabled: false } });
  }
});

test("chains ⚙ -> «Расширенные настройки»: toggle USB-тетеринг / PdaNet ON, persists across reload, toggle OFF", async ({ page, request }) => {
  await request.put("/api/settings/tun_allow_tethering_adapters", { data: { enabled: false } });
  try {
    await page.goto("/");
    await page.getByTestId(TID.settings).click();
    const dlg = page.getByTestId(TID.settingsDlg);
    await expect(dlg).toBeVisible();

    const adv = dlg.getByTestId("chains-advanced-section");
    await expect(adv).toBeVisible();
    const toggle = adv.getByTestId("chains-advanced-toggle");
    await expect(toggle).toContainText("Расширенные настройки");
    await toggle.click();

    const sec = adv.getByTestId("tun-tethering-section");
    await expect(sec).toBeVisible();
    await expect(sec).toHaveAttribute("data-on", "0");
    await expect(sec).toContainText("Разрешить USB-тетеринг / PdaNet для TUN");
    await expect(sec.getByTestId("tun-tethering-hint")).toBeVisible();
    const sw = sec.getByTestId("tun-tethering-switch");
    await expect(sw).toHaveAttribute("data-state", "unchecked");

    const putOn = page.waitForResponse((r) => r.url().endsWith("/api/settings/tun_allow_tethering_adapters") && r.request().method() === "PUT");
    await sw.click();
    expect(JSON.parse((await putOn).request().postData() ?? "{}")).toEqual({ enabled: true });
    await expect(sw).toHaveAttribute("data-state", "checked");
    await expect(sec).toHaveAttribute("data-on", "1");
    expect(await (await request.get("/api/settings/tun_allow_tethering_adapters")).json()).toEqual({ enabled: true });

    // Reload and verify persistence
    await page.reload();
    await page.getByTestId(TID.settings).click();
    const dlg2 = page.getByTestId(TID.settingsDlg);
    await expect(dlg2).toBeVisible();
    const adv2 = dlg2.getByTestId("chains-advanced-section");
    await adv2.getByTestId("chains-advanced-toggle").click();
    const sec2 = adv2.getByTestId("tun-tethering-section");
    await expect(sec2).toBeVisible();
    await expect(sec2).toHaveAttribute("data-on", "1");
    const sw2 = sec2.getByTestId("tun-tethering-switch");
    await expect(sw2).toHaveAttribute("data-state", "checked");

    const putOff = page.waitForResponse((r) => r.url().endsWith("/api/settings/tun_allow_tethering_adapters") && r.request().method() === "PUT");
    await sw2.click();
    expect(JSON.parse((await putOff).request().postData() ?? "{}")).toEqual({ enabled: false });
    await expect(sw2).toHaveAttribute("data-state", "unchecked");
    await expect(sec2).toHaveAttribute("data-on", "0");
    expect(await (await request.get("/api/settings/tun_allow_tethering_adapters")).json()).toEqual({ enabled: false });
  } finally {
    await request.put("/api/settings/tun_allow_tethering_adapters", { data: { enabled: false } });
  }
});

test("/api/sandbox/reset restores tun_allow_tethering_adapters to false", async ({ request }) => {
  await request.put("/api/settings/tun_allow_tethering_adapters", { data: { enabled: true } });
  expect(await (await request.get("/api/settings/tun_allow_tethering_adapters")).json()).toEqual({ enabled: true });
  expect((await request.post("/api/sandbox/reset")).ok()).toBe(true);
  expect(await (await request.get("/api/settings/tun_allow_tethering_adapters")).json()).toEqual({ enabled: false });
  expect((await state(request)).tun_allow_tethering_adapters).toBe(false);
});
