import { expect, test, type Page } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/** Tab "Прокси" of the main window shell over the SANDBOX backend (main_ui/sandbox/proxies.py: fake upstreams in the
 * shared demo nodes Proxy-1..8; Proxy-1 is protected by a profile, Proxy-3 is a bridge, Proxy-8 has the classic On-Bridge). */
test.describe.configure({ mode: "serial" });

const SHOTS = process.env.V2S_SHOTS || path.join(process.env.TEMP || os.tmpdir(), "v2s_shots_proxies");
const UUID = (i: number) => `5a1d0b7e-0000-4000-8000-0000000000${String(i).padStart(2, "0")}`;
const PRIV = Buffer.from(Array.from({ length: 32 }, (_, i) => i)).toString("base64");
const PUB = Buffer.from(Array.from({ length: 32 }, (_, i) => i + 1)).toString("base64");
const wgConf = (host = "198.51.100.40", priv = PRIV) =>
  `[Interface]\nPrivateKey = ${priv}\nAddress = 10.8.0.2/32\nDNS = 1.1.1.1\n\n[Peer]\nPublicKey = ${PUB}\nEndpoint = ${host}:51820\nAllowedIPs = 0.0.0.0/0\n`;
const awgConf = () => wgConf("198.51.100.41").replace("DNS = 1.1.1.1\n", "DNS = 1.1.1.1\nJc = 4\nJmin = 40\nJmax = 70\nS1 = 20\nS2 = 30\nH1 = 1\nH2 = 2\nH3 = 3\nH4 = 4\n");

test.beforeEach(async ({ request }) => {
  expect((await request.post("/api/main/sandbox/reset")).ok()).toBe(true);
});

const open = async (page: Page, sid: string) => {
  await page.goto(`/main#/proxies/${sid}`);
  await expect(page.getByTestId(`proxies-tabpanel-${sid}`)).toBeVisible();
  return page.getByTestId(`proxies-tabpanel-${sid}`);
};
const shot = async (page: Page, name: string) => {
  fs.mkdirSync(SHOTS, { recursive: true });
  // no secret may be on the page when it is captured
  const html = await page.content();
  for (const s of [UUID(1), UUID(2), "SANDBOXprivateKEY", "sandbox-pass-07", PRIV]) expect(html, `secret on screenshot ${name}`).not.toContain(s);
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
};

test("proxies: side list with search, panel of the node, status text, no secrets in the DOM", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  const bodies: string[] = [];
  page.on("response", async (r) => {
    if (r.url().includes("/api/main/") && !r.url().includes("/secret") && !r.url().includes("/events")) bodies.push(await r.text().catch(() => ""));
  });
  await page.goto("/main#/proxies");
  await expect(page.getByTestId("proxies-page")).toBeVisible();
  await expect(page).toHaveURL(/#\/proxies\/Proxy-1$/);
  await expect(page.locator('[data-testid^="proxies-tab-"]')).toHaveCount(8);
  await expect(page.getByTestId("proxies-count")).toHaveText(/Прокси: 8/);
  const p = page.getByTestId("proxies-tabpanel-Proxy-1");
  await expect(p.getByTestId("node-status-text")).toHaveText("Работает: SOCKS5 :1081 | HTTP :11081");
  await expect(p.getByTestId("node-status-dot")).toHaveAttribute("data-state", "running");
  await expect(p.getByTestId("node-tag-label")).toContainText("Профиль: Рабочий");
  await expect(p.getByTestId("node-upstream-summary")).toContainText("vless1.example.net:443 (VLESS");
  await expect(p.getByTestId("node-url")).toHaveValue("");
  await page.getByTestId("proxies-search").fill("wire");
  await expect(page.locator('[data-testid^="proxies-tab-"]')).toHaveCount(1);
  await expect(page.getByTestId("proxies-count")).toHaveText(/1 из 8/);
  await page.getByTestId("proxies-tab-Proxy-4").click();
  await expect(page).toHaveURL(/#\/proxies\/Proxy-4$/);
  await expect(page.getByTestId("proxies-tabpanel-Proxy-4").getByTestId("node-proto-wireguard")).toBeChecked();
  await page.getByTestId("proxies-search").fill("zzz");
  await expect(page.getByTestId("proxies-empty")).toHaveText("Ничего не найдено");
  await page.getByTestId("proxies-search").fill("");
  await shot(page, "01_panel_wireguard");
  for (const b of bodies) for (const s of [UUID(1), UUID(2), "SANDBOXprivateKEY", "sandbox-pass-07"]) expect(b).not.toContain(s);
  expect(errs).toEqual([]);
});

test("proxies: Старт / Стоп of a stopped node, the log gets the lines (SSE)", async ({ page }) => {
  const p = await open(page, "Proxy-3");
  await expect(p.getByTestId("node-status-text")).toHaveText("SOCKS5 — остановлен");
  await p.getByTestId("node-toggle").click();
  await expect(p.getByTestId("node-status-text")).toHaveText("Работает: SOCKS5 :1083 | HTTP :11083");
  await expect(p.getByTestId("node-toggle")).toHaveText(/Стоп/);
  await expect(page.getByTestId("proxies-tab-Proxy-3").locator("[data-state]")).toHaveAttribute("data-state", "running");
  await p.getByTestId("node-toggle").click();
  await expect(p.getByTestId("node-status-text")).toHaveText("SOCKS5 — остановлен");
  await expect(p.getByTestId("node-log")).toContainText("Proxy stopped", { timeout: 10_000 });
});

test("proxies: start without a link -> no_url; vmess -> не поддерживается; new empty node", async ({ page }) => {
  await page.goto("/main#/proxies");
  await page.getByTestId("proxies-add").click();
  await page.getByTestId("proxies-add-vless").click();
  await expect(page).toHaveURL(/#\/proxies\/Proxy-9$/);
  const p = page.getByTestId("proxies-tabpanel-Proxy-9");
  await expect(p.getByTestId("node-port")).toHaveValue("1080");
  await p.getByTestId("node-apply").click();
  await expect(p.getByTestId("node-apply-error")).toContainText("Введите ссылку VLESS");
  await p.getByTestId("node-toggle").click();
  await expect(page.getByText("Введите ссылку VLESS").last()).toBeVisible();
  await p.getByTestId("node-url").fill("vmess://eyJhZGQiOiJ4In0=");
  await p.getByTestId("node-apply").click();
  await expect(p.getByTestId("node-apply-error")).toContainText("vmess:// не поддерживается");
  await expect(p.getByTestId("node-proto-unsupported")).toContainText("не поддерживается");
});

test("proxies: rename and reorder (inline), order validation", async ({ page }) => {
  const p = await open(page, "Proxy-3");
  await p.getByTestId("node-name-edit").click();
  await p.getByTestId("node-name-input").fill("Хельсинки мост");
  const renamed = page.waitForResponse((resp) => resp.request().method() === "PATCH" && resp.url().endsWith("/api/main/proxies/Proxy-3"), { timeout: 20_000 });
  await p.getByTestId("node-name-input").press("Enter");
  expect((await renamed).ok()).toBe(true);
  await expect(p.getByTestId("node-name")).toHaveText("Хельсинки мост");
  await expect(page.getByTestId("proxies-tab-Proxy-3")).toContainText("Хельсинки мост");
  await p.getByTestId("node-order-edit").click();
  await p.getByTestId("node-order-input").fill("-1");
  await p.getByTestId("node-order-save").click();
  await expect(p.getByTestId("node-order-error")).toHaveText("Номер не может быть отрицательным");
  await p.getByTestId("node-order-input").fill("abc");
  await p.getByTestId("node-order-save").click();
  await expect(p.getByTestId("node-order-error")).toHaveText("Введите число");
  await p.getByTestId("node-order-input").fill("1,5");
  const reordered = page.waitForResponse((resp) => resp.request().method() === "PATCH" && resp.url().endsWith("/api/main/proxies/Proxy-3"), { timeout: 20_000 });
  await p.getByTestId("node-order-save").click();
  expect((await reordered).ok()).toBe(true);
  await expect(p.getByTestId("node-order")).toHaveText("#1.5");
  const ids = await page.locator('[data-testid^="proxies-tab-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.slice(12)));
  expect(ids.slice(0, 3)).toEqual(["Proxy-1", "Proxy-3", "Proxy-2"]);
});

test("proxies: host / port validation (strict), taken port, protected node locked", async ({ page }) => {
  const p = await open(page, "Proxy-3");
  await p.getByTestId("node-port").fill("70000");
  await expect(p.getByTestId("node-listen-error")).toContainText("1..55535");
  await expect(p.getByTestId("node-listen-save")).toBeDisabled();
  await p.getByTestId("node-port").fill("1082");
  await p.getByTestId("node-listen-save").click();
  await expect(p.getByTestId("node-listen-error")).toContainText("занят узлом DE Frankfurt VLESS");
  await p.getByTestId("node-host").fill("bad host");
  await p.getByTestId("node-port").fill("1999");
  await expect(p.getByTestId("node-listen-error")).toContainText("Некорректный адрес");
  await p.getByTestId("node-host").fill("127.0.0.1");
  await p.getByTestId("node-listen-save").click();
  await expect(p.getByTestId("node-listen-save")).toBeDisabled();
  await expect(page.getByTestId("proxies-tab-Proxy-3")).toContainText(":1999");
  const p1 = await open(page, "Proxy-1");
  await expect(p1.getByTestId("node-host")).toBeDisabled();
  await expect(p1.getByTestId("node-port")).toBeDisabled();
  await expect(p1.getByTestId("node-route-lock")).toContainText("Рабочий");
  await expect(p1.getByTestId("node-flag-system")).toBeDisabled();
});

test("proxies: Killswitch switch + badge; verify on a stopped node; flags saved", async ({ page, request }) => {
  const p = await open(page, "Proxy-3");
  await expect(p.getByTestId("node-ks-badge")).toHaveText("ВЫКЛ");
  await p.getByTestId("node-killswitch").click();
  await expect(p.getByTestId("node-ks-badge")).toHaveText("АКТИВЕН");
  await p.getByTestId("node-verify-ks").click();
  await expect(page.getByText("Запустите прокси перед проверкой утечки.")).toBeVisible();
  await p.getByTestId("node-flag-work").click();
  await p.getByTestId("node-flag-telegram").click();
  await expect(p.getByTestId("node-flag-telegram")).toHaveAttribute("data-state", "checked");
  const n = (await (await request.get("/api/main/proxies/Proxy-3")).json()).node;
  expect(n).toMatchObject({ killswitch: true, work_proxy: true, telegram_proxy: true, bridge: true });
  const p1 = await open(page, "Proxy-1");
  await p1.getByTestId("node-verify-ks").click();
  await expect(p1.getByTestId("node-ks-result")).toHaveAttribute("data-state", "ok", { timeout: 10_000 });
  await expect(p1.getByTestId("node-ks-result")).toContainText("Утечек нет");
});

test("proxies: VLESS field masked; 👁 asks /secret explicitly; hiding drops it from the page", async ({ page }) => {
  const p = await open(page, "Proxy-2");
  const f = p.getByTestId("node-url");
  await expect(f).not.toHaveAttribute("data-shown");
  await expect(f).toHaveValue("");
  await expect(f).toHaveAttribute("placeholder", /сохранено/);
  expect(await page.content()).not.toContain(UUID(2));
  await shot(page, "02_vless_masked");
  const req = page.waitForRequest((r) => r.url().endsWith("/api/main/proxies/Proxy-2/secret"));
  await p.getByTestId("node-url-reveal").click();
  await req;
  await expect(f).toHaveAttribute("data-shown", "true");
  await expect(f).toHaveValue(new RegExp(UUID(2)));
  await p.getByTestId("node-url-reveal").click();
  await expect(f).toHaveValue("");
  await expect(f).not.toHaveAttribute("data-shown");
});

test("proxies: WireGuard .conf pasted into the VLESS field switches the protocol; protected node asks (pinned)", async ({ page }) => {
  const p = await open(page, "Proxy-3");
  await p.getByTestId("node-url").fill(wgConf());
  await p.getByTestId("node-apply").click();
  await expect(p.getByTestId("node-proto-wireguard")).toBeChecked();
  await expect(p.getByTestId("node-upstream-summary")).toContainText("198.51.100.40:51820 (WireGuard");
  await expect(p.getByTestId("node-status-text")).toHaveText(/Работает/);
  // protected node: a new link -> question; "Отмена" keeps the old link
  const p1 = await open(page, "Proxy-1");
  await p1.getByTestId("node-url").fill(`vless://${UUID(77)}@new.example.net:443?type=tcp&security=tls#n`);
  await p1.getByTestId("node-apply").click();
  await expect(page.getByTestId("confirm-dialog")).toBeVisible();
  await expect(page.getByTestId("confirm-text")).toContainText("Новая ссылка меняет выходной IP");
  await page.getByTestId("confirm-cancel").click();
  await expect(p1.getByTestId("node-url")).toHaveValue("");
  await expect(p1.getByTestId("node-upstream-summary")).toContainText("vless1.example.net");
  await p1.getByTestId("node-url").fill(`vless://${UUID(77)}@new.example.net:443?type=tcp&security=tls#n`);
  await p1.getByTestId("node-apply").click();
  await page.getByTestId("confirm-ok").click();
  await expect(p1.getByTestId("node-upstream-summary")).toContainText("new.example.net:443");
});

test("proxies: SOCKS5 editor - bad link, fields with a masked password, port validation", async ({ page }) => {
  const p = await open(page, "Proxy-6");
  await expect(p.getByTestId("node-proto-socks5")).toBeChecked();
  await expect(p.getByTestId("node-upstream-summary")).toContainText("198.51.100.77:1080 (SOCKS5 • user: demo)");
  await p.getByTestId("node-upstream-edit").click();
  const d = page.getByTestId("socks-dialog");
  await d.getByTestId("socks-link").fill("socks5://broken");
  await d.getByTestId("socks-apply-link").click();
  await expect(d.getByTestId("socks-error")).toContainText("Не удалось прочитать ссылку");
  await d.getByTestId("socks-open-manual").click();
  await expect(d.getByTestId("socks-address")).toHaveValue("198.51.100.77");
  await expect(d.getByTestId("socks-pass")).toHaveValue("");
  await expect(d.getByTestId("socks-pass")).toHaveAttribute("placeholder", /сохранено/);
  await shot(page, "03_socks_manual");
  await d.getByTestId("socks-port").fill("0");
  await d.getByTestId("socks-ok").click();
  await expect(d.getByTestId("socks-error")).toHaveText("Укажите порт 1-65535");
  await d.getByTestId("socks-port").fill("1090");
  await d.getByTestId("socks-ok").click();
  await expect(d).toBeHidden();
  await expect(p.getByTestId("node-upstream-summary")).toContainText("198.51.100.77:1090");
  const secret = await (await page.request.get("/api/main/proxies/Proxy-6/secret")).json();
  expect(secret.url).toContain("sandbox-pass-07");          // empty password field kept the saved password
});

test("proxies: WireGuard editor - masked key kept, required PublicKey, AmneziaWG config switches the editor, export", async ({ page }) => {
  const p = await open(page, "Proxy-4");
  await p.getByTestId("node-upstream-edit").click();
  const d = page.getByTestId("wg-dialog");
  await expect(d.getByTestId("wg-endpoint")).toHaveValue("198.51.100.4");
  await expect(d.getByTestId("wg-private-key")).toHaveValue("");
  await expect(d.getByTestId("wg-private-key")).toHaveAttribute("placeholder", /сохранено/);
  await d.getByTestId("wg-public-key").fill("");
  await d.getByTestId("wg-ok").click();
  await expect(d.getByTestId("wg-error")).toContainText("PublicKey");
  await d.getByTestId("wg-public-key").fill(PUB);
  await d.getByTestId("wg-port").fill("51900");
  await d.getByTestId("wg-ok").click();
  await expect(d).toBeHidden();
  await expect(p.getByTestId("node-upstream-summary")).toContainText("198.51.100.4:51900 (WireGuard");
  expect((await (await page.request.get("/api/main/proxies/Proxy-4/secret")).json()).url).toBeTruthy();
  // AmneziaWG config pasted into the WireGuard editor -> the editor switches
  await p.getByTestId("node-upstream-edit").click();
  await d.getByTestId("wg-paste").click();
  await d.getByTestId("wg-paste-text").fill(awgConf());
  await d.getByTestId("wg-paste-ok").click();
  await expect(d).toHaveAttribute("data-kind", "amneziawg");
  await expect(d.getByTestId("wg-awg-text")).toHaveValue(/Jc = 4/);
  const dl = page.waitForEvent("download");
  await d.getByTestId("wg-export").click();
  expect((await dl).suggestedFilename()).toMatch(/\.conf$/);
  await d.getByTestId("wg-ok").click();
  await expect(d).toBeHidden();
  await expect(p.getByTestId("node-proto-amneziawg")).toBeChecked();
  await expect(p.getByTestId("node-upstream-summary")).toContainText("AmneziaWG");
});

test("proxies: add a SOCKS5 node by dialog; Cancel creates nothing", async ({ page, request }) => {
  await page.goto("/main#/proxies");
  await page.getByTestId("proxies-add").click();
  await page.getByTestId("proxies-add-wireguard").click();
  await expect(page.getByTestId("wg-dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  expect((await (await request.get("/api/main/proxies")).json()).items).toHaveLength(8);
  await page.getByTestId("proxies-add").click();
  await page.getByTestId("proxies-add-socks5").click();
  await page.getByTestId("socks-link").fill("socks5://u:p@203.0.113.5:1080");
  await page.getByTestId("socks-apply-link").click();
  await expect(page).toHaveURL(/#\/proxies\/Proxy-9$/);
  const p = page.getByTestId("proxies-tabpanel-Proxy-9");
  await expect(p.getByTestId("node-proto-socks5")).toBeChecked();
  await expect(p.getByTestId("node-upstream-summary")).toContainText("203.0.113.5:1080");
  // route action from the shell header: #/proxies/_add_openvpn opens the OpenVPN editor
  await page.goto("/main#/proxies/_add_openvpn");
  await expect(page.getByTestId("ovpn-dialog")).toBeVisible();
});

test("proxies: OpenVPN editor - saved profile kept, via validation, install asks and is refused in the sandbox", async ({ page }) => {
  const p = await open(page, "Proxy-7");
  await expect(p.getByTestId("node-onbridge")).toBeDisabled();
  await expect(p.getByTestId("node-onbridge-why")).toContainText("OpenVPN");
  await p.getByTestId("node-upstream-edit").click();
  const d = page.getByTestId("ovpn-dialog");
  await expect(d.getByTestId("ovpn-user")).toHaveValue("demo-user");
  await expect(d.getByTestId("ovpn-pass")).toHaveAttribute("placeholder", /сохранено/);
  await d.getByTestId("ovpn-install").click();
  await page.getByTestId("confirm-ok").click();
  await expect(page.getByText("в песочнице установка OpenVPN не выполняется")).toBeVisible();
  await d.getByTestId("ovpn-via").fill("bad");
  await d.getByTestId("ovpn-save").click();
  await expect(d.getByTestId("ovpn-error")).toHaveText("Прокси для подключения - host:port");
  await d.getByTestId("ovpn-via").fill("127.0.0.1:1081");
  await d.getByTestId("ovpn-name").fill("NL OVPN через SOCKS");
  await d.getByTestId("ovpn-save").click();
  await expect(d).toBeHidden();
  await expect(p.getByTestId("node-upstream-summary")).toContainText("через 127.0.0.1:1081");
  await expect(p.getByTestId("node-name")).toHaveText("NL OVPN через SOCKS");
});

test("proxies: groups - tick / clear / new (empty and taken names refused)", async ({ page }) => {
  const p = await open(page, "Proxy-4");
  await expect(p.getByTestId("node-groups")).toContainText("Unsorted");
  await p.getByTestId("node-groups").click();
  await page.getByTestId("node-group-item-g1").click();
  await expect(p.getByTestId("node-groups")).toContainText("📁 Работа");
  await p.getByTestId("node-groups").click();
  await page.getByTestId("node-group-clear").click();
  await expect(p.getByTestId("node-groups")).toContainText("Unsorted");
  await p.getByTestId("node-groups").click();
  await page.getByTestId("node-group-new").click();
  await page.getByTestId("group-new-ok").click();
  await expect(page.getByTestId("group-new-error")).toContainText("не может быть пустым");
  await page.getByTestId("group-new-name").fill("работа");
  await page.getByTestId("group-new-ok").click();
  await expect(page.getByTestId("group-new-error")).toContainText("уже существует");
  await page.getByTestId("group-new-name").fill("Телеграм");
  await page.getByTestId("group-new-ok").click();
  await expect(p.getByTestId("node-groups")).toContainText("📁 Телеграм");
});

test("proxies: On-Bridge via a chain - switch, label, OnBridgeDialog (pool / first / sets / drop)", async ({ page }) => {
  const p3 = await open(page, "Proxy-3");
  await expect(p3.getByTestId("node-onbridge")).toBeDisabled();        // a bridge cannot go through a bridge
  const p = await open(page, "Proxy-2");
  await p.getByTestId("node-onbridge").click();
  await expect(p.getByTestId("node-chain-bridge")).toContainText("On-Bridge · DE Frankfurt VLESS");
  await p.getByTestId("node-chain-bridge").click();
  const d = page.getByTestId("ob-dialog");
  await expect(d.getByTestId("ob-now")).toContainText("FI Helsinki VLESS :1083");
  await expect(d.getByTestId("ob-drop")).toBeDisabled();               // the last bridge of the pool
  await d.getByTestId("ob-pool-Proxy-3").click();
  await expect(d.getByTestId("ob-all-off")).toBeVisible();
  await expect(d.getByTestId("ob-save")).toBeDisabled();
  await d.getByTestId("ob-pool-Proxy-3").click();
  await d.getByTestId("ob-source-sets").click();
  await expect(d.getByTestId("ob-set-set1")).toBeChecked();
  await expect(d.getByTestId("ob-row-Proxy-1")).toBeVisible();          // the set "Быстрые NL+DE" (Proxy-1, Proxy-2 - itself left out)
  await d.getByTestId("ob-pref-Proxy-1").click();
  await shot(page, "04_onbridge_dialog");
  await d.getByTestId("ob-save").click();
  await expect(d).toBeHidden();
  const v = await (await page.request.get("/api/main/proxies/Proxy-2/onbridge")).json();
  expect(v).toMatchObject({ source: "sets", pref: "Proxy-1" });
  await p.getByTestId("node-onbridge").click();
  await expect(p.getByTestId("node-chain-bridge")).toHaveCount(0);
});

test("proxies: classic On-Bridge -> migrate dialog (plan, run)", async ({ page }) => {
  const p = await open(page, "Proxy-8");
  await expect(p.getByTestId("node-onbridge-classic")).toBeVisible();
  await expect(page.getByTestId("proxies-migrate")).toHaveText(/\(1\)/);
  await p.getByTestId("node-migrate").click();
  const d = page.getByTestId("ob-migrate-dialog");
  await expect(d.getByTestId("ob-migrate-row-Proxy-8")).toHaveAttribute("data-action", "chain");
  await d.getByTestId("ob-migrate-go").click();
  await expect(d.getByTestId("ob-migrate-result")).toContainText("Перенесено: 1");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("proxies-migrate")).toHaveCount(0);
  await expect(p.getByTestId("node-chain-bridge")).toContainText("On-Bridge · DE On-Bridge");
});

test("proxies: strict delete - protected refused, preview, delete; shown WorkSpace -> take out", async ({ page, request }) => {
  const p1 = await open(page, "Proxy-1");
  await p1.getByTestId("node-delete").click();
  const d = page.getByTestId("del-dialog");
  await expect(d.getByTestId("del-locked-Proxy-1")).toContainText("Рабочий");
  await expect(d.getByTestId("del-confirm")).toBeDisabled();
  await d.getByTestId("del-cancel").click();
  const p = await open(page, "Proxy-6");
  await p.getByTestId("node-delete").click();
  await expect(d.getByTestId("del-item-Proxy-6")).toContainText("SOCKS local");
  await d.getByTestId("del-confirm").click();
  await expect(page.getByTestId("proxies-tab-Proxy-6")).toHaveCount(0);
  await expect(page).toHaveURL(/#\/proxies\/Proxy-5$/);
  // the shown WorkSpace «Дом» (groups g2): "Убрать из WorkSpace" keeps the proxy
  expect((await request.put("/api/main/app/workspace", { data: { id: "ws2" } })).ok()).toBe(true);
  await page.reload();
  await page.getByTestId("proxies-tabpanel-Proxy-5").getByTestId("node-delete").click();
  await expect(d.getByTestId("del-full")).toBeVisible();
  await d.getByTestId("del-ws-remove").click();
  await expect(page.getByText("Убрано из WorkSpace «Дом»: 1")).toBeVisible();
  await expect(page.getByTestId("proxies-tab-Proxy-5")).toBeVisible();
});

test("proxies: batch of .conf - files, error row, duplicate unticked, names, add; no key in the DOM", async ({ page }) => {
  await page.goto("/main#/proxies");
  await page.getByTestId("proxies-conf-batch").click();
  const d = page.getByTestId("cb-dialog");
  await d.getByTestId("cb-pick").setInputFiles([
    { name: "nl-1.conf", mimeType: "text/plain", buffer: Buffer.from(wgConf("198.51.100.50")) },
    { name: "nl-2.conf", mimeType: "text/plain", buffer: Buffer.from(wgConf("198.51.100.51")) },
    { name: "broken.conf", mimeType: "text/plain", buffer: Buffer.from("[Interface]\nPrivateKey = x\n") },
  ]);
  await expect(d.locator('[data-testid^="cb-row-status-"]')).toHaveCount(3);
  await expect(d.locator('[data-error="true"] [data-testid^="cb-row-check-"]')).toBeDisabled();
  await expect(d.getByTestId("cb-count")).toHaveText("Будет добавлено: 2");
  expect(await page.content()).not.toContain(PRIV);
  await shot(page, "05_conf_batch");
  await d.getByTestId("cb-row-remove-1").click();
  await expect(d.getByTestId("cb-count")).toHaveText("Будет добавлено: 1");
  await d.getByTestId("cb-row-name-0").fill("Пакет NL");
  await d.getByTestId("cb-add").click();
  await expect(d).toBeHidden();
  await expect(page).toHaveURL(/#\/proxies\/Proxy-9$/);
  await expect(page.getByTestId("proxies-tabpanel-Proxy-9").getByTestId("node-name")).toHaveText("Пакет NL");
  await expect(page.getByTestId("proxies-tabpanel-Proxy-9").getByTestId("node-proto-wireguard")).toBeChecked();
  // the same .conf again -> duplicate, unticked
  await page.getByTestId("proxies-conf-batch").click();
  await d.getByTestId("cb-text").fill(wgConf("198.51.100.50"));
  await d.getByTestId("cb-read-text").click();
  await expect(d.getByTestId("cb-row-status-0")).toContainText("дубликат");
  await expect(d.getByTestId("cb-row-check-0")).not.toBeChecked();
  await expect(d.getByTestId("cb-add")).toBeDisabled();
});

test("proxies: subscription wizard - counters, errors, new group, start after", async ({ page }) => {
  await page.goto("/main#/proxies");
  await page.getByTestId("proxies-subscription").click();
  const d = page.getByTestId("sub-dialog");
  await expect(d.getByTestId("sub-step")).toHaveAttribute("data-step", "1");
  await d.getByTestId("sub-next").click();
  await d.getByTestId("sub-url").fill("ftp://x");
  await d.getByTestId("sub-next").click();
  await expect(d.getByTestId("sub-error")).toContainText("http:// или https://");
  await d.getByTestId("sub-url").fill("https://example.org/fail");
  await d.getByTestId("sub-next").click();
  await expect(d.getByTestId("sub-error")).toContainText("Не удалось загрузить подписку");
  await d.getByTestId("sub-url").fill("https://example.org/empty");
  await d.getByTestId("sub-next").click();
  await expect(d.getByTestId("sub-no-links")).toBeVisible();
  await expect(d.getByTestId("sub-add")).toBeDisabled();
  await d.getByTestId("sub-back").click();
  await d.getByTestId("sub-url").fill("https://example.org/sub?token=abc");
  await d.getByTestId("sub-next").click();
  await expect(d.getByTestId("sub-preview")).toHaveAttribute("data-count", "3");
  await expect(d.getByTestId("sub-preview")).toContainText("других типов 1, битых 1");
  await expect(d.getByTestId("sub-preview")).not.toContainText("token");
  await d.getByTestId("sub-group-new").click();
  await d.getByTestId("sub-group-name").fill("Подписка А");
  await d.getByTestId("sub-start-after").check();
  await d.getByTestId("sub-add").click();
  await expect(d.getByTestId("sub-result")).toContainText("Добавлено прокси: 3");
  await expect(d.getByTestId("sub-result")).toContainText("«Подписка А»");
  await page.keyboard.press("Escape");
  await expect(page.locator('[data-testid^="proxies-tab-"]')).toHaveCount(11);
  await expect(page.getByTestId("proxies-tabpanel-Proxy-9").getByTestId("node-status-text")).toHaveText(/Работает/);
});

test("proxies: globe ok / fail, IP history table / empty, check geo on a stopped node", async ({ page }) => {
  const p = await open(page, "Proxy-1");
  await p.getByTestId("node-globe").click();
  await expect(p.getByTestId("node-globe")).toHaveAttribute("data-state", "checking");
  await expect(p.getByTestId("node-globe")).toHaveAttribute("data-state", "ok", { timeout: 10_000 });
  await expect(p.getByTestId("node-ip-line")).toContainText("IP 203.0.113.11");
  await p.getByTestId("node-ip-history").click();
  await expect(page.getByTestId("iphist-table").locator("tbody tr")).toHaveCount(3);
  await page.keyboard.press("Escape");
  const p3 = await open(page, "Proxy-3");
  await expect(p3.getByTestId("node-ip-line")).toHaveText("IP ещё не подтверждён");
  await p3.getByTestId("node-globe").click();
  await expect(p3.getByTestId("node-globe")).toHaveAttribute("data-state", "fail", { timeout: 10_000 });
  await expect(p3.getByTestId("node-globe")).toHaveAttribute("data-state", "idle", { timeout: 10_000 });
  await p3.getByTestId("node-ip-history").click();
  await expect(page.getByTestId("iphist-empty")).toBeVisible();
  await page.keyboard.press("Escape");
  await p3.getByTestId("node-check-geo").click();
  await expect(page.getByText("запустите прокси для проверки IP")).toBeVisible();
});

