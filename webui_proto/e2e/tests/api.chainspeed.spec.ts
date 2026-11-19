import { expect, test, type Page } from "@playwright/test";

// ⚙ "Скорость обновлений" (API.md "Speed presets") over the SANDBOX backend: GET / PUT / POST apply of
// /api/settings/chains_speed and the slider of "Моды → Цепочки" ⚙ "Настройки цепочек" (preview on move, PUT on
// release, persisted across a reload, the pending_restart notice + "Применить сейчас").
test.describe.configure({ mode: "serial" });

const ORDER = ["max", "fast", "eco", "min"];
const LABELS = ["Максимальная", "Быстрая", "Экономная", "Минимальная"];

test.beforeAll(async ({ request }) => {
  const meta = (await (await request.get("/api/state")).json()).meta ?? {};
  if (meta.sandbox !== true) throw new Error(`backend is not in sandbox mode: ${JSON.stringify(meta)}`);
  await request.post("/api/sandbox/reset");
});

test.afterAll(async ({ request }) => {
  await request.post("/api/sandbox/reset");
});

async function openDialog(page: Page) {
  await page.goto("/main#/mods/chains");
  await page.getByTestId("btn-settings").click();
  const sec = page.getByTestId("speed-section");
  await expect(sec).toBeVisible();
  await expect(page.getByTestId("speed-slider")).toBeVisible();
  return sec;
}

/** a drag in progress: the value moves (input) without the release (change) */
async function dragTo(page: Page, i: number) {
  await page.getByTestId("speed-slider").evaluate((el, v) => {
    const inp = el as HTMLInputElement;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(inp, String(v));
    inp.dispatchEvent(new Event("input", { bubbles: true }));
  }, i);
}

test("API: shape, slider order, 422", async ({ request }) => {
  const g = await (await request.get("/api/settings/chains_speed")).json();
  expect(g.preset).toBe("max");
  expect(g.default).toBe("max");
  expect(g.presets.map((p: { id: string }) => p.id)).toEqual(ORDER);
  expect(g.presets.map((p: { label: string }) => p.label)).toEqual(LABELS);
  expect(g.presets.map((p: { summary: { detect_silent_s: number } }) => p.summary.detect_silent_s)).toEqual([38, 48, 58, 88]);
  expect(g.pending_restart).toBe(false);
  expect((await request.put("/api/settings/chains_speed", { data: { preset: "turbo" } })).status()).toBe(422);
});

test("slider: 4 presets, the summary follows a drag, nothing stored until the release", async ({ page, request }) => {
  const sec = await openDialog(page);
  await expect(sec).toHaveAttribute("data-preset", "max");
  await expect(page.getByTestId("speed-label")).toHaveText(LABELS);
  await expect(page.getByTestId("speed-current")).toHaveText("сейчас: Максимальная");
  const sum = page.getByTestId("speed-summary");
  await expect(sum).toHaveAttribute("data-id", "max");
  await expect(page.getByTestId("speed-sum-probe")).toHaveText("каждые 10 с");
  await expect(page.getByTestId("speed-sum-detect")).toHaveText("за 26 с - 38 с");
  await expect(page.getByTestId("speed-sum-cpu")).toHaveText("5–22 % от всех ядер, фон vless2socks");
  await expect(page.getByTestId("speed-instant")).toContainText("мгновенно в любом пресете: выход процесса xray / узла");
  await expect(page.getByTestId("speed-pending")).toHaveCount(0);

  let puts = 0;
  page.on("request", (r) => { if (r.method() === "PUT" && r.url().endsWith("/api/settings/chains_speed")) puts++; });
  await dragTo(page, 3);
  await expect(sum).toHaveAttribute("data-id", "min");
  await expect(page.getByTestId("speed-sum-probe")).toHaveText("каждые 60 с");
  await expect(page.getByTestId("speed-sum-reserve")).toHaveText("каждые 10 мин");
  await expect(page.getByTestId("speed-sum-observatory")).toHaveText("каждые 30 с");
  await expect(page.getByTestId("speed-sum-front")).toHaveText("каждые 30 с");
  await expect(page.getByTestId("speed-sum-watcher")).toHaveText("60 с");
  await expect(page.getByTestId("speed-sum-detect")).toHaveText("за 26 с - 88 с");
  await expect(page.getByTestId("speed-sum-stale")).toHaveText("10 мин");
  await expect(page.getByTestId("speed-sum-excl")).toHaveText("за 35 с (уровни) · 65 с (фронт)");
  await expect(page.getByTestId("speed-sum-cpu")).toContainText("2–16 %");
  await expect(page.getByTestId("speed-preview-note")).toBeVisible();
  await dragTo(page, 2);
  await expect(page.getByTestId("speed-sum-reserve")).toHaveText("каждые 2,5 мин");
  await page.waitForTimeout(400);
  expect(puts).toBe(0);
  expect((await (await request.get("/api/settings/chains_speed")).json()).preset).toBe("max");
  await expect(page.getByTestId("speed-current")).toHaveText("сейчас: Максимальная");
});

test("release (keyboard) stores the preset by PUT; it survives a reload; a label click stores too", async ({ page, request }) => {
  await openDialog(page);
  const put = page.waitForResponse((r) => r.url().endsWith("/api/settings/chains_speed") && r.request().method() === "PUT");
  await page.getByTestId("speed-slider").focus();
  await page.keyboard.press("ArrowRight");
  expect(JSON.parse((await put).request().postData() ?? "{}")).toEqual({ preset: "fast" });
  await expect(page.getByTestId("speed-section")).toHaveAttribute("data-preset", "fast");
  await expect(page.getByTestId("speed-current")).toHaveText("сейчас: Быстрая");
  expect((await (await request.get("/api/settings/chains_speed")).json()).preset).toBe("fast");

  await page.reload();
  await page.getByTestId("btn-settings").click();
  await expect(page.getByTestId("speed-section")).toHaveAttribute("data-preset", "fast");
  await expect(page.getByTestId("speed-slider")).toHaveValue("1");
  await expect(page.getByTestId("speed-summary")).toHaveAttribute("data-id", "fast");

  const put2 = page.waitForResponse((r) => r.url().endsWith("/api/settings/chains_speed") && r.request().method() === "PUT");
  await page.getByTestId("speed-label").filter({ hasText: "Экономная" }).click();
  expect(JSON.parse((await put2).request().postData() ?? "{}")).toEqual({ preset: "eco" });
  await expect(page.getByTestId("speed-section")).toHaveAttribute("data-preset", "eco");
  await expect(page.getByTestId("speed-slider")).toHaveValue("2");
});

test("pending_restart: notice with the stale chains, «Применить сейчас» -> confirm -> POST apply -> notice gone", async ({ page, request }) => {
  const g = await (await request.get("/api/settings/chains_speed")).json();
  expect(g.preset).toBe("eco");
  test.skip(!g.stale.length, "no running chains in the sandbox");
  expect(g.pending_restart).toBe(true);
  const st = await (await request.get("/api/state")).json();
  const names = g.stale.map((cid: string) => st.chains.find((c: { id: string }) => c.id === cid)?.name ?? cid);

  await openDialog(page);
  await expect(page.getByTestId("speed-section")).toHaveAttribute("data-pending", "1");
  const txt = page.getByTestId("speed-pending-text");
  await expect(txt).toContainText("интервалы проверок в xray применятся при перезапуске цепочек:");
  await expect(txt).toContainText(names[0]);
  // no horizontal overflow: the section stays inside the dialog
  await page.waitForTimeout(400);                                   // the dialog's open animation (zoom)
  const geo = await page.getByTestId("dlg-settings").evaluate((d) => {
    const s = d.querySelector('[data-testid="speed-section"]')!.getBoundingClientRect();
    const b = d.getBoundingClientRect();
    return { sw: d.scrollWidth, cw: d.clientWidth, sr: s.right, br: b.right };
  });
  expect(geo.sw, JSON.stringify(geo)).toBeLessThanOrEqual(geo.cw);
  expect(geo.sr).toBeLessThanOrEqual(geo.br);
  if (process.env.CHAINSPEED_SHOTS) {
    const out = process.env.CHAINSPEED_SHOTS;
    await page.getByTestId("speed-section").scrollIntoViewIfNeeded();
    for (const theme of ["light", "dark"]) {
      await page.evaluate((t) => document.documentElement.classList.toggle("dark", t === "dark"), theme);
      await page.waitForTimeout(250);
      const box = (await page.getByTestId("dlg-settings").boundingBox())!;
      await page.screenshot({ path: `${out}/chainspeed_${theme}.png`, clip: box });
    }
  }
  await page.getByTestId("btn-speed-apply").click();
  const dlg = page.getByTestId("dlg-confirm-speed-apply");
  await expect(dlg).toBeVisible();
  await expect(dlg).toContainText("оборвутся на несколько секунд");
  await expect(dlg).toContainText(names[0]);
  const post = page.waitForResponse((r) => r.url().endsWith("/api/settings/chains_speed/apply") && r.request().method() === "POST");
  await dlg.getByTestId("btn-confirm-ok").click();
  const a = await (await post).json();
  expect(a.restarted).toEqual(g.stale);
  await expect(page.getByTestId("speed-pending")).toHaveCount(0);
  await expect(page.getByTestId("speed-section")).toHaveAttribute("data-pending", "0");
  // the re-GET a few seconds later keeps it clean
  await page.waitForResponse((r) => r.url().endsWith("/api/settings/chains_speed") && r.request().method() === "GET", { timeout: 8000 });
  await expect(page.getByTestId("speed-pending")).toHaveCount(0);
  expect((await (await request.get("/api/settings/chains_speed")).json()).pending_restart).toBe(false);
});

test("/api/sandbox/reset: back to max, nothing pending", async ({ request }) => {
  await request.post("/api/sandbox/reset");
  const g = await (await request.get("/api/settings/chains_speed")).json();
  expect(g.preset).toBe("max");
  expect(g.pending_restart).toBe(false);
});
