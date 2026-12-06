import { expect, test, type Page } from "@playwright/test";
import { L, open, selectChain, watchConsole } from "./helpers";

// Black window of "Цепочки" (14.11.2026): the backend sends Chain.bridge as API.md describes it
// (sets:[{id,name,size}], sources:[{sid,name,...}], current:{sid,name}), the panel rendered those objects as
// React children -> React error #31 -> no error boundary -> the whole tree unmounted, only the body #111318 left.
// Opening hop 1 (bridge1) of any service On-Bridge chain did it.

const rootFilled = async (page: Page) =>
  expect.poll(() => page.evaluate(() => document.getElementById("root")?.innerHTML.length ?? 0)).toBeGreaterThan(500);

test("bridge panel of a service chain survives switching chains / App.exe page / dialogs (mock)", async ({ page }) => {
  const errs = watchConsole(page);
  const missing: string[] = [];
  page.on("response", (r) => { if (r.status() >= 400) missing.push(r.url()); });
  await open(page);
  for (let round = 0; round < 2; round++) {
    await selectChain(page, "chain-4");
    await L(page).hop(0).click();
    const panel = page.getByTestId("bridge-panel");
    await expect(panel).toBeVisible();
    await expect(page.getByTestId("bridge-item").first()).toBeVisible();
    await expect(panel).not.toContainText("[object Object]");
    await page.keyboard.press("Escape");
    await rootFilled(page);
    // App.exe page and back, another chain, settings
    await page.getByTestId("btn-apps").click();
    await expect(page.getByTestId("apps-page")).toBeVisible();
    await expect(page.getByTestId("btn-apps-add")).toBeEnabled();
    await expect(page.getByTestId("apps-page")).not.toContainText("служебная цепочка On-Bridge: меняется из Обзора");
    if (round === 0) {
      await page.getByTestId("btn-apps-add").click();
      await page.getByTestId("btn-apps-add-name").click();
      await page.getByTestId("app-name-input").fill("WorkApp.exe");
      await page.getByTestId("btn-app-name-ok").click();
      await expect(page.getByTestId("apps-page")).toContainText("WorkApp.exe");
      await page.getByTestId("btn-app-detach").first().click();
      await page.getByTestId("dlg-confirm-app-detach").getByRole("button", { name: "Отвязать" }).click();
      await expect(page.getByTestId("apps-page")).not.toContainText("WorkApp.exe");
    }
    await page.getByTestId("btn-apps-back").click();
    await selectChain(page, "chain-1");
    await L(page).hop(0).click();
    await expect(L(page).hopPopover()).toBeVisible();
    await page.keyboard.press("Escape");
    await page.getByTestId("btn-settings").click();
    await expect(page.getByTestId("dlg-settings")).toBeVisible();
    await page.keyboard.press("Escape");
    await rootFilled(page);
  }
  // sets source: the set names come as {id,name,size}
  await selectChain(page, "chain-4");
  await L(page).hop(0).click();
  await page.getByTestId("btn-bridge-sets").click();
  await expect(page.getByTestId("dlg-sets-pick")).toBeVisible();
  await page.getByTestId("sets-pick-item").first().click();
  await page.getByTestId("btn-sets-pick-ok").click();
  await expect(page.getByTestId("dlg-sets-pick")).toBeHidden();
  await L(page).hop(0).click();
  const panel = page.getByTestId("bridge-panel");
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("⭐");
  await expect(panel).not.toContainText("[object Object]");
  await rootFilled(page);
  // a missing static resource (favicon) is not a render error
  expect(errs.filter((e) => !e.includes("Failed to load resource")), missing.join(", ")).toEqual([]);
});

// The exact wire shape of server.bridge_json (no ?mock: /api is routed to a fixture).
const node = (id: string, name: string, cc: string, bridge = false) => ({ id, name, proto: "vless", country: cc, host: "192.0.2.1", port: 1100, bridge, running: true });
const hop = (index: number, ref: string, label: string, extra: Record<string, unknown> = {}) => ({
  index, id: `h${index}`, kind: "proxy", ref, label, type: "vless", country: null, socket: false, fast: false, reserve: false,
  lock: false, auto: false, port: null, status: "ok", ping_ms: 50, role: index ? "выход" : "bridge1", ...extra,
});
const chain = (id: string, name: string, hops: unknown[], extra: Record<string, unknown> = {}) => ({
  id, name, owner: "", enabled: true, state: "up", local_socks: 1901, local_http: 11901, exit_ip: "198.51.100.7",
  exit_country: "DE", hops, apps: [], units: [], ...extra,
});
function liveState(over: { svcError?: unknown } = {}) {
  return {
    meta: { mode: "live", mod_up: true, sandbox: false, max_hops: 8, max_subs: 3, hop_types: ["vless"] },
    nodes: [node("Proxy-1", "DE Frankfurt", "DE", true), node("Proxy-2", "NL Amsterdam", "NL", true), node("Proxy-9", "GERMANY-SOCKS-1", "DE")],
    sets: [{ id: "set-2", name: "Набор VLESS", type: "vless", size: 2, builtin: false }],
    failover_sets: [],
    chains: [
      chain("chain-8", "Обычная", [hop(0, "Proxy-1", "DE Frankfurt"), hop(1, "Proxy-2", "NL Amsterdam")]),
      chain("chain-13", "On-Bridge · GERMANY-SOCKS-1", [hop(0, "Proxy-1", "DE Frankfurt", { pool: ["Proxy-1", "Proxy-2"], sets: ["set-2"] }), hop(1, "Proxy-9", "GERMANY-SOCKS-1")], {
        service: true, service_node: "Proxy-9", error: over.svcError ?? null,
        bridge: {
          source: "sets",
          sets: [{ id: "set-2", name: "Набор VLESS", size: 2 }],
          sources: [
            { sid: "Proxy-1", name: "DE Frankfurt", excluded: false, in_pool: true, exclude_problem: null },
            { sid: "Proxy-2", name: "NL Amsterdam", excluded: false, in_pool: true, exclude_problem: null },
          ],
          excluded: [],
          pool: ["Proxy-1", "Proxy-2"],
          current: { sid: "Proxy-1", name: "DE Frankfurt" },
          drop_problem: null,
          remove_set_problem: "последний набор",
        },
      }),
    ],
  };
}
async function routeLive(page: Page, state: unknown) {
  await page.route("**/api/**", async (r) => {
    const req = r.request();
    const url = new URL(req.url());
    if (req.method() === "GET" && url.pathname === "/api/state") return r.fulfill({ json: state });
    if (url.pathname === "/api/events") return r.fulfill({ status: 200, contentType: "text/event-stream", body: ": idle\n\n" });
    if (req.method() === "GET" && /\/apps$/.test(url.pathname)) return r.fulfill({ json: [] });
    return r.fulfill({ status: 404, json: { detail: "not in the fixture" } });
  });
}

test("bridge panel: live wire shape (objects) renders, no blank window", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await routeLive(page, liveState());
  await open(page, "");
  await expect(page.getByTestId("mode-badge")).toHaveAttribute("data-mode", "live");
  for (let round = 0; round < 2; round++) {
    await selectChain(page, "chain-13");
    await L(page).hop(0).click();
    const panel = page.getByTestId("bridge-panel");
    await expect(panel).toBeVisible();
    await expect(panel).toContainText("⭐ Набор VLESS");
    await expect(page.getByTestId("bridge-item")).toHaveCount(2);
    await expect(panel).toContainText("NL Amsterdam");
    await expect(panel).toContainText("DE Frankfurt");
    await expect(panel).not.toContainText("[object Object]");
    await page.keyboard.press("Escape");
    await page.getByTestId("btn-apps").click();
    await expect(page.getByTestId("apps-page")).toBeVisible();
    await page.getByTestId("btn-apps-back").click();
    await selectChain(page, "chain-8");
    await rootFilled(page);
  }
  // the hop table ⋯ menu of hop 1 opens the same panel
  await selectChain(page, "chain-13");
  await page.getByTestId("hop-row-menu").first().click();
  await expect(page.getByTestId("bridge-panel")).toBeVisible();
  await rootFilled(page);
  expect(errs).toEqual([]);
});

test("error boundary: a render error of the detail keeps the window, another chain recovers", async ({ page }) => {
  await routeLive(page, liveState({ svcError: { code: 7, text: "not a string" } }));
  await open(page, "");
  await selectChain(page, "chain-8");
  await L(page).row("chain-13").click();
  const err = page.getByTestId("error-panel");
  await expect(err).toBeVisible();
  await expect(err.getByTestId("error-text")).not.toBeEmpty();
  await expect(page.getByTestId("btn-error-reload")).toBeVisible();
  await expect(L(page).rows()).toHaveCount(2); // the list and the header stay
  await rootFilled(page);
  await L(page).row("chain-8").click();
  await expect(err).toBeHidden();
  await expect(L(page).detail()).toBeVisible();
});
