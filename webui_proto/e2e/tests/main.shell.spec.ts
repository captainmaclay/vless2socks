import { expect, test } from "@playwright/test";

test("main shell: nav, sandbox badge, every tab renders", async ({ page }) => {
  const errs: string[] = [];
  page.on("pageerror", (e) => errs.push(e.message));
  await page.goto("/main#/overview");
  await expect(page.getByTestId("main-shell")).toBeVisible();
  await expect(page.getByTestId("main-mode")).toHaveAttribute("data-mode", "sandbox");
  for (const t of ["overview", "proxies", "mods", "settings", "backup", "wsl", "localization", "update"]) {
    await page.getByTestId(`nav-${t}`).click();
    await expect(page.getByTestId(`main-tab-${t}`)).toBeVisible();
    await expect(page.getByTestId("main-tab-error")).toHaveCount(0);
  }
  expect(errs).toEqual([]);
});

test("main API: nodes in the sandbox", async ({ request }) => {
  const meta = await (await request.get("/api/main/meta")).json();
  expect(meta.sandbox).toBe(true);
  const nodes = (await (await request.get("/api/main/nodes")).json()).nodes;
  expect(nodes.length).toBeGreaterThan(3);
  expect(JSON.stringify(nodes)).not.toMatch(/vless:\/\/|PrivateKey|password/i);
});
