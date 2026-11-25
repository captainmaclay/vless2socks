import { expect, type Locator, type Page } from "@playwright/test";

/** Selectors: data-testid from frontend/TESTIDS.md (step 4). Keep ids in this one place. */
export const TID = {
  // header
  modeBadge: "mode-badge",
  bannerModDown: "banner-mod-down",
  selectMode: "btn-select-mode",
  checkAll: "btn-check-all",
  sets: "btn-sets",
  settings: "btn-settings",
  theme: "btn-theme",
  // list
  newChain: "btn-new-chain",
  listClone: "btn-list-clone",
  listRename: "btn-list-rename",
  listStartStop: "btn-list-startstop",
  listDelete: "btn-list-delete",
  chainRow: "chain-row",
  chainCheck: "chain-check",
  selectBar: "select-bar",
  selectSp: "btn-select-sp",
  selectStd: "btn-select-std",
  // detail
  chainDetail: "chain-detail",
  chainTitle: "chain-title",
  chainTotal: "chain-total",
  clone: "btn-clone",
  apps: "btn-apps",
  chainMenu: "btn-chain-menu",
  hopCard: "hop-card",
  hopRow: "hop-row",
  hopPanel: "hop-panel",
  graph: "chain-graph", // not in TESTIDS.md: falls back to .react-flow
  // units
  unitsPanel: "units-panel",
  unitRow: "unit-row",
  unitRemove: "btn-unit-remove",
  // apps page
  appsPage: "apps-page",
  appsBack: "btn-apps-back",
  appsAdd: "btn-apps-add",
  appsAddName: "btn-apps-add-name",
  appNameDlg: "dlg-app-name",
  appNameInput: "app-name-input",
  appNameOk: "btn-app-name-ok",
  appRow: "app-row",
  appDetach: "btn-app-detach",
  // dialogs
  picker: "dlg-picker",
  pickerKindProxy: "picker-kind-proxy",
  pickerKindSets: "picker-kind-sets",
  pickerNode: "picker-node",
  pickerSet: "picker-set",
  pickerSetsOk: "btn-picker-sets-ok",
  rename: "dlg-rename",
  renameInput: "rename-input",
  renameSave: "btn-rename-save",
  setsDlg: "dlg-sets",
  setRow: "set-row",
  setEditBtn: "btn-set-edit",
  setDelete: "btn-set-delete",
  setNew: "btn-set-new",
  setEditDlg: "dlg-set-edit",
  setName: "set-name",
  setSave: "btn-set-save",
  settingsDlg: "dlg-settings",
  awgDedupe: "btn-awg-dedupe",
  reserveDlg: "dlg-reserve",
  reserveNodes: "reserve-nodes",
  reserveOk: "btn-reserve-ok",
  confirmOk: "btn-confirm-ok",
  confirmCancel: "btn-confirm-cancel",
  // «Резервный узел 2» (RESERVE2_DONOR_CONTRACT.md §1.4): the slot-1 ids + data-slot="2" / data-reserve-chain="2"
  rsvchainPlaque: "rsvchain-plaque",
  rsvchainOnoff: "rsvchain-onoff",
  rsvchainBlock: "rsvchain-block",
  rsvchainEnabledSwitch: "rsvchain-enabled-switch",
  rsvNode: "rsv-node",
  rsv2Plaque: "rsv2-plaque",
  rsv2Section: "rsv2-section",
  rsv2Switch: "rsv2-switch",
  rsv2Hint: "rsv2-hint",
  modsRsv2Row: "mods-rsv2-row",
  modsRsv2: "mods-rsv2",
  modsRsv2Open: "mods-rsv2-open",
  modsRsv2Hint: "mods-rsv2-hint",
  // «Донор прокси вне очереди» (RESERVE2_DONOR_CONTRACT.md §2.5)
  donorNode: "donor-node",
  donorLent: "donor-lent",
  chainDonor: "chain-donor",
  chainLent: "chain-lent",
  rsvchainDonors: "rsvchain-donors",
  rsvchainDonor: "rsvchain-donor",
  donorSection: "donor-section",
  donorSwitch: "donor-switch",
  donorHint: "donor-hint",
  modsDonorRow: "mods-donor-row",
  modsDonor: "mods-donor",
  // «Общие VLESS-прокси Главного и Резервного»
  sharedVlessSection: "shared-vless-section",
  sharedVlessSwitch: "shared-vless-switch",
  sharedVlessHint: "shared-vless-hint",
  modsSharedVlessRow: "mods-shared-vless-row",
  modsSharedVless: "mods-shared-vless",
  modsSharedVlessHint: "mods-shared-vless-hint",
} as const;

export const L = (page: Page) => {
  const t = (id: string) => page.getByTestId(id);
  return {
    t,
    rows: () => t(TID.chainRow),
    row: (cid: string) => page.locator(`[data-testid="${TID.chainRow}"][data-chain="${cid}"]`),
    list: () => page.locator("aside").first(),
    detail: () => t(TID.chainDetail),
    detailName: () => t(TID.chainTitle),
    graph: () => t(TID.graph).or(page.locator(".react-flow")).first(),
    hops: () => t(TID.hopCard),
    hop: (i: number) => page.locator(`[data-testid="${TID.hopCard}"][data-hop="${i}"]`),
    hopPopover: () => t(TID.hopPanel).first(),
    newChain: () => t(TID.newChain),
    picker: () => t(TID.picker),
    pickerSearch: () => t(TID.picker).getByPlaceholder(/Поиск/),
    pickerItems: () => t(TID.pickerNode),
    renameDialog: () => t(TID.rename),
    renameInput: () => t(TID.renameInput),
    renameSave: () => t(TID.renameSave),
    clone: () => t(TID.clone),
    confirm: (id?: string) => (id ? t(id) : page.locator('[data-dialog="confirm"]')),
    confirmOk: () => t(TID.confirmOk),
    confirmCancel: () => t(TID.confirmCancel),
    theme: () => t(TID.theme),
  };
};

/** Collect console errors / page errors; assert empty at the end of a test. */
export function watchConsole(page: Page): string[] {
  const errs: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errs.push(`console: ${m.text()}`); });
  page.on("pageerror", (e) => errs.push(`pageerror: ${e.message}`));
  return errs;
}

export async function open(page: Page, query = "?mock=1") {
  await page.goto(`/${query}`);
  await expect(L(page).rows().first()).toBeVisible({ timeout: 15_000 });
}

export async function selectChain(page: Page, cid: string) {
  await L(page).row(cid).click();
  await expect(L(page).detail()).toBeVisible();
}

export async function clickDelete(page: Page) {
  await page.getByTestId(TID.listDelete).click();
}

/** Text of the visible graph hop cards (ping badges are inside). */
export async function pingTexts(page: Page): Promise<string> {
  return (await L(page).hops().allInnerTexts()).join("|");
}

export async function noHorizontalScroll(page: Page) {
  const r = await page.evaluate(() => ({
    sw: document.documentElement.scrollWidth,
    cw: document.documentElement.clientWidth,
    bsw: document.body.scrollWidth,
  }));
  expect(r.sw, `documentElement scrollWidth ${r.sw} > clientWidth ${r.cw}`).toBeLessThanOrEqual(r.cw);
  expect(r.bsw, `body scrollWidth ${r.bsw} > clientWidth ${r.cw}`).toBeLessThanOrEqual(r.cw);
}

export type { Locator };
