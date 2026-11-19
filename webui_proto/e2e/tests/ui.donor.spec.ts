import { expect, test } from "@playwright/test";
import { L, TID, open, selectChain, watchConsole } from "./helpers";

// «Донор прокси вне очереди» (RESERVE2_DONOR_CONTRACT.md §2.5, 18.11.2026): a dead level of the main node / Р1 / Р2
// takes a live proxy of another chain - in the recipient's scheme the card donor-node, the LAST of the level's ladder
// (after the own proxy and the reserves 1..3), «донор: <прокси> из <цепочки>», a click opens the donor chain; the donor
// chain's hop shows donor-lent «отдан донором: <получатель>»; the list: chain-donor at the recipient, chain-lent at the
// donor; the block of Р1 / Р2: rsvchain-donors > rsvchain-donor; ⚙ of the chains: donor-section / donor-switch /
// donor-hint. Mock backend (?mock=1): ?donor=<cid>:<hop>[:<sid>[:<from>]] (default chain-0:0), ?donorvia=1,
// ?donoroff=1. The mods ⚙ (mods-donor) is the main window over the sandbox: api.donor.spec.ts.

const RC1 = "chain-90";
const RC2 = "chain-91";
const donorAt = (page: import("@playwright/test").Page, hop: number) =>
  L(page).detail().locator(`[data-testid="${TID.donorNode}"][data-hop="${hop}"]`);

test("the main node: donor-node is the last card of the level's ladder (after «Резервный узел»), a click opens the donor chain", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, "?mock=1&donor=chain-0:0&rsvat=chain-0:0");
  await selectChain(page, "chain-0");
  const d = L(page).detail();
  const card = donorAt(page, 0);
  await expect(card).toHaveCount(1);
  await expect(card).toHaveAttribute("data-mode", "member");
  await expect(card).toHaveAttribute("data-status", /^(ok|dead|unknown)$/);
  // data-in-use "1" | "0" (absent - not probed yet); data-unit only on a sub-chain's donor (hop 0 here: absent)
  expect([null, "0", "1"]).toContain(await card.getAttribute("data-in-use"));
  expect(await card.getAttribute("data-unit")).toBeNull();
  const sid = await card.getAttribute("data-sid");
  const from = await card.getAttribute("data-from");
  expect(sid).toBeTruthy();
  expect(from).toBeTruthy();
  expect(from).not.toBe("chain-0");
  await expect(card).toContainText(/донор: .+ из .+/);
  // the last of the ladder: under the hop and under every reserve card of that level
  const hop = d.locator('[data-testid="hop-card"][data-hop="0"]');
  const rsv = d.locator(`[data-testid="${TID.rsvNode}"][data-hop="0"]`);
  await expect(rsv.first()).toBeVisible();
  await expect(async () => {
    const c = (await card.boundingBox())!;
    const h = (await hop.boundingBox())!;
    expect(c.y).toBeGreaterThan(h.y);
    for (const r of await rsv.all()) expect(c.y).toBeGreaterThan((await r.boundingBox())!.y);
  }).toPass({ timeout: 5_000 });
  // not a stored reserve: no × on it
  await expect(card.getByTestId("rsv-remove")).toHaveCount(0);
  // the list: chain-donor at the recipient, chain-lent at the donor chain
  await expect(L(page).row("chain-0").getByTestId(TID.chainDonor)).toHaveAttribute("data-count", "1");
  await expect(L(page).row(from!).getByTestId(TID.chainLent)).toBeVisible();
  await expect(L(page).row(from!).getByTestId(TID.chainDonor)).toHaveCount(0);
  // a click -> the donor chain, its hop says «отдан донором: Главный узел»
  await card.click();
  await expect(d.getByTestId("chain-title")).not.toHaveText("Главный узел");
  const lent = d.getByTestId(TID.donorLent);
  await expect(lent).toHaveCount(1);
  await expect(lent).toHaveAttribute("data-to", "chain-0");
  await expect(lent).toContainText("отдан донором: Главный узел");
  expect(errs).toEqual([]);
});

test("?donor=<cid>:<hop>:<sid>:<from>: Р1 gets the given proxy; rsvchain-donors in its block; ?donorvia=1 - mode via", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, `?mock=1&donor=${RC1}:0:n-de-fra:chain-2`);
  await selectChain(page, RC1);
  const card = donorAt(page, 0);
  await expect(card).toHaveAttribute("data-sid", "n-de-fra");
  await expect(card).toHaveAttribute("data-from", "chain-2");
  await expect(card).toContainText("донор: DE Frankfurt · Hetzner из Стрим DE");
  const blk = L(page).detail().getByTestId(TID.rsvchainBlock);
  const rows = blk.getByTestId(TID.rsvchainDonors).getByTestId(TID.rsvchainDonor);
  await expect(rows).toHaveCount(1);
  await expect(rows).toHaveAttribute("data-hop", "0");
  await expect(rows).toHaveAttribute("data-sid", "n-de-fra");
  await expect(rows).toHaveAttribute("data-from", "chain-2");
  await expect(L(page).row(RC1).getByTestId(TID.chainDonor)).toHaveAttribute("data-count", "1");
  await expect(L(page).row("chain-2").getByTestId(TID.chainLent)).toBeVisible();
  // the chain without a donor: no rows in the block of Р1 when the donor is elsewhere
  await open(page, "?mock=1&donor=chain-0:0");
  await selectChain(page, RC1);
  await expect(L(page).detail().getByTestId(TID.rsvchainDonor)).toHaveCount(0);
  await expect(L(page).row(RC1).getByTestId(TID.chainDonor)).toHaveCount(0);

  await open(page, "?mock=1&donor=chain-0:0&donorvia=1");
  await selectChain(page, "chain-0");
  await expect(donorAt(page, 0)).toHaveAttribute("data-mode", "via");
  expect(errs).toEqual([]);
});

test("Р2 as a recipient: donor-node in its scheme and rsvchain-donor in its block (data-slot=2)", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page, `?mock=1&rsv2=1&donor=${RC2}:0`);
  await selectChain(page, RC2);
  await expect(donorAt(page, 0)).toHaveCount(1);
  const blk = L(page).detail().locator(`[data-testid="${TID.rsvchainBlock}"][data-slot="2"]`);
  await expect(blk.getByTestId(TID.rsvchainDonor)).toHaveCount(1);
  await expect(L(page).row(RC2).getByTestId(TID.chainDonor)).toHaveAttribute("data-count", "1");
  expect(errs).toEqual([]);
});

test("no donor without ?donor; ⚙ donor-switch (default on, ?donoroff=1 off) takes the donor off / back", async ({ page }) => {
  const errs = watchConsole(page);
  await open(page);
  await selectChain(page, "chain-0");
  await expect(L(page).detail().getByTestId(TID.donorNode)).toHaveCount(0);
  await expect(page.getByTestId(TID.chainDonor)).toHaveCount(0);
  await expect(page.getByTestId(TID.chainLent)).toHaveCount(0);

  await open(page, "?mock=1&donor=chain-0:0");
  await selectChain(page, "chain-0");
  await page.getByTestId(TID.settings).click();
  const set = page.getByTestId(TID.settingsDlg);
  const sec = set.getByTestId(TID.donorSection);
  await expect(sec).toHaveAttribute("data-on", "1");
  await expect(sec).toContainText("Донор прокси вне очереди");
  await expect(set.getByTestId(TID.donorHint)).toContainText("Если у Главного или Резервного узла звено мертво");
  await set.getByTestId(TID.donorSwitch).click();
  await expect(sec).toHaveAttribute("data-on", "0");
  await page.keyboard.press("Escape");
  await expect(L(page).detail().getByTestId(TID.donorNode)).toHaveCount(0);
  await expect(page.getByTestId(TID.chainDonor)).toHaveCount(0);

  await open(page, "?mock=1&donor=chain-0:0&donoroff=1");
  await selectChain(page, "chain-0");
  await expect(L(page).detail().getByTestId(TID.donorNode)).toHaveCount(0);
  await page.getByTestId(TID.settings).click();
  await expect(set.getByTestId(TID.donorSection)).toHaveAttribute("data-on", "0");
  await set.getByTestId(TID.donorSwitch).click();
  await expect(set.getByTestId(TID.donorSection)).toHaveAttribute("data-on", "1");
  await page.keyboard.press("Escape");
  await expect(donorAt(page, 0)).toHaveCount(1);
  expect(errs).toEqual([]);
});
