import { expect, test, type Page } from "@playwright/test";

/** "Моды -> Приложения" ⚙ -> the dialog apps-settings-dlg, «Подключать к цепочке без дубля» = NOT settings apps_chain_clone
 * (docs/main/api_mod_apps.md) over the SANDBOX backend: the duplicate is off by default (the switch is on); on -> choosing an ordinary chain gives the app its own copy (owner = the app, its
 * own port), choosing it again reuses that copy; off -> the chain itself. Demo: chain-1 Discord's own, chain-2
 * "DE → KZ" (no owner), chain-3 service On-Bridge. */
test.describe.configure({ mode: "serial" });

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});
test.afterAll(async ({ request }) => {
  await request.post("/api/main/sandbox/reset");
});

const A = "/api/main/mod/apps";

async function open(page: Page) {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await page.goto("/main#/mods/apps");
  await expect(page.getByTestId("mods-section-apps")).toBeVisible();
  return errs;
}
const state = async (page: Page) => (await page.request.get(`${A}/state`)).json();
const telegram = async (page: Page) => (await state(page)).instances[0].apps[1];
const chainCount = async (page: Page) => (await state(page)).chains_n as number;

/** ⚙ -> the settings dialog; returns its switch «Подключать к цепочке без дубля» */
async function gear(page: Page) {
  await page.getByTestId("apps-gear").click();
  await expect(page.getByTestId("apps-settings-dlg")).toBeVisible();
  return page.getByTestId("apps-settings-noclone");
}
async function closeGear(page: Page) {
  await page.getByTestId("apps-settings-close").click();
  await expect(page.getByTestId("apps-settings-dlg")).toHaveCount(0);
}

async function choose(page: Page, cid: string) {
  await page.getByTestId("apps-chain-choose-telegram1").click();
  await page.getByTestId(`apps-chooser-card-${cid}`).dblclick();
}

test("api apps clone: off by default, PUT round trip, 422 not a bool, state and chooser", async ({ request }) => {
  expect(await (await request.get(`${A}/chain_clone`)).json()).toEqual({ enabled: false });
  expect((await (await request.get(`${A}/state`)).json()).chain_clone).toBe(false);
  for (const data of [{ enabled: "yes" }, { enabled: 1 }, {}, { enabled: null }])
    expect((await request.put(`${A}/chain_clone`, { data })).status()).toBe(422);
  let ch = await (await request.get(`${A}/chooser?sys=telegram1`)).json();
  expect(ch.chain_clone).toBe(false);
  const free = () => ch.items.find((x: { id: string }) => x.id === "chain-2");
  expect(free()).toMatchObject({ copy: false, clone: "" });
  expect(ch.items.find((x: { id: string }) => x.id === "chain-3")).toMatchObject({ service: true, copy: true });

  expect(await (await request.put(`${A}/chain_clone`, { data: { enabled: true } })).json()).toEqual({ enabled: true });
  expect((await (await request.get(`${A}/state`)).json()).chain_clone).toBe(true);
  ch = await (await request.get(`${A}/chooser?sys=telegram1`)).json();
  expect(ch.chain_clone).toBe(true);
  expect(free()).toMatchObject({ copy: true, clone: "" });
  // Discord's own chain is taken as is by Discord
  const own = (await (await request.get(`${A}/chooser?sys=discord1`)).json()).items.find((x: { id: string }) => x.id === "chain-1");
  expect(own.copy).toBe(false);

  // on: an own copy, the same copy again
  const use = async (sys: string) => (await (await request.post(`${A}/action`, { data: { op: "chain_use", sys, cid: "chain-2" } })).json());
  const r1 = await use("telegram1");
  expect(r1.cid).not.toBe("chain-2");
  const r2 = await use("telegram1");
  expect(r2.cid).toBe(r1.cid);
  ch = await (await request.get(`${A}/chooser?sys=telegram1`)).json();
  const copy = ch.items.find((x: { id: string }) => x.id === r1.cid);
  expect(copy.view).toMatchObject({ owner: "telegram1", service: false });
  expect(copy.view.port).toBeTruthy();
  expect(copy.view.port).not.toBe(free().view.port);
  expect(free().clone).toBe(copy.name);
  expect((await (await request.get(`${A}/state`)).json()).chains_n).toBe(4);

  // off: the chain itself
  expect(await (await request.put(`${A}/chain_clone`, { data: { enabled: false } })).json()).toEqual({ enabled: false });
  expect((await use("steam1")).cid).toBe("chain-2");
  expect((await (await request.get(`${A}/state`)).json()).chains_n).toBe(4);
});

test("apps clone: ⚙ - modal, «без дубля» on by default with its hint, off -> the chooser marks the duplicate", async ({ page }) => {
  const errs = await open(page);
  const sw = await gear(page);
  const dlg = page.getByTestId("apps-settings-dlg");
  await expect(dlg.getByRole("heading")).toHaveText("Настройки мода «Приложения»");
  await expect(page.getByTestId("apps-settings-noclone-row")).toContainText("Подключать к цепочке без дубля");
  const hint = page.getByTestId("apps-settings-noclone-hint");
  await expect(hint).toContainText("подключается к самой выбранной цепочке, без копии");
  await expect(hint).toContainText("создаётся дубль цепочки");
  await expect(hint).toContainText("On-Bridge копируются всегда");
  await expect(sw).toHaveAttribute("data-state", "checked");
  await expect(page.getByTestId("apps-settings-noclone-row")).toHaveAttribute("data-on", "1");
  // modal: Escape closes it too
  await page.keyboard.press("Escape");
  await expect(dlg).toHaveCount(0);

  // без дубля: no duplicate mark at the ordinary chain, the service one still says "копия"
  await page.getByTestId("apps-app-chain-telegram1").click();
  await page.getByTestId("apps-chain-choose-telegram1").click();
  await expect(page.getByTestId("apps-chooser-card-chain-2")).toBeVisible();
  await expect(page.getByTestId("apps-chooser-copy-chain-2")).toHaveCount(0);
  await expect(page.getByTestId("apps-chooser-card-chain-3")).toContainText("будет создана копия");
  await page.getByTestId("apps-dlg-no").click();

  // the switch off -> PUT {enabled: true}
  const put = page.waitForRequest((r) => r.method() === "PUT" && r.url().endsWith(`${A}/chain_clone`));
  await (await gear(page)).click();
  expect((await put).postDataJSON()).toEqual({ enabled: true });
  await expect(page.getByTestId("apps-settings-noclone")).toHaveAttribute("data-state", "unchecked");
  await expect(page.getByTestId("apps-settings-noclone-row")).toHaveAttribute("data-on", "0");
  await expect.poll(async () => (await (await page.request.get(`${A}/chain_clone`)).json()).enabled).toBe(true);
  await closeGear(page);

  // after a reload the dialog shows the saved state
  await page.reload();
  await expect(page.getByTestId("mods-section-apps")).toBeVisible();
  await expect(await gear(page)).toHaveAttribute("data-state", "unchecked");
  await closeGear(page);

  await page.getByTestId("apps-app-chain-telegram1").click();
  await page.getByTestId("apps-chain-choose-telegram1").click();
  await expect(page.getByTestId("apps-chooser-copy-chain-2")).toHaveText("⧉ дубль");
  await expect(page.getByTestId("apps-chooser-card-chain-2")).toContainText("будет создан дубль цепочки для приложения");
  await expect(page.getByTestId("apps-chooser-copy-chain-3")).toHaveCount(0);   // service: its own "копия" line
  await page.getByTestId("apps-dlg-no").click();
  expect(errs).toEqual([]);
});

test("apps clone: on - choosing an ordinary chain gives the app its copy, again - the same copy; off - the chain itself", async ({ page, request }) => {
  await request.put(`${A}/chain_clone`, { data: { enabled: true } });
  await open(page);
  const n = await chainCount(page);
  await page.getByTestId("apps-app-chain-telegram1").click();
  await choose(page, "chain-2");
  await expect(page.getByTestId("apps-status")).toHaveText(/Создан дубль цепочки DE → KZ: Telegram · DE → KZ/);
  const ed = page.getByTestId("apps-chain-editor-telegram1");
  await expect(ed.getByTestId("apps-chain-name")).toHaveText("⛓ Telegram · DE → KZ");
  const app = await telegram(page);
  expect(app.chain).toMatchObject({ owner: "telegram1", service: false, name: "Telegram · DE → KZ" });
  expect(app.chain.id).not.toBe("chain-2");
  expect(await chainCount(page)).toBe(n + 1);
  const copyId = app.chain.id as string;

  // again: the chooser names the existing duplicate; choosing the original reuses it
  await page.getByTestId("apps-chain-choose-telegram1").click();
  await expect(page.getByTestId(`apps-chooser-card-${copyId}`)).toContainText("✓ сейчас у приложения");
  await expect(page.getByTestId("apps-chooser-copy-chain-2")).toHaveAttribute("data-clone", "Telegram · DE → KZ");
  await expect(page.getByTestId("apps-chooser-card-chain-2")).toContainText("уже есть дубль Telegram · DE → KZ");
  await page.getByTestId("apps-chooser-card-chain-2").dblclick();
  await expect(page.getByTestId("apps-status")).toHaveText(/Дубль Telegram · DE → KZ цепочки DE → KZ стоит первым/);
  expect((await telegram(page)).chain.id).toBe(copyId);
  expect(await chainCount(page)).toBe(n + 1);

  // «без дубля» on: Steam takes the chain itself
  const sw = await gear(page);
  await expect(sw).toHaveAttribute("data-state", "unchecked");
  const put = page.waitForRequest((r) => r.method() === "PUT" && r.url().endsWith(`${A}/chain_clone`));
  await sw.click();
  expect((await put).postDataJSON()).toEqual({ enabled: false });
  await expect(sw).toHaveAttribute("data-state", "checked");
  await expect.poll(async () => (await (await request.get(`${A}/chain_clone`)).json()).enabled).toBe(false);
  await closeGear(page);
  await page.reload();
  await expect(await gear(page)).toHaveAttribute("data-state", "checked");
  await closeGear(page);
  const r = await (await request.post(`${A}/action`, { data: { op: "chain_use", sys: "steam1", cid: "chain-2" } })).json();
  expect(r.cid).toBe("chain-2");
  expect(await chainCount(page)).toBe(n + 1);
});
