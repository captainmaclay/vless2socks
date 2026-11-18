import { expect, test } from "@playwright/test";
import { L, open, selectChain } from "./helpers";

// "→ next node from the favorites" over the SANDBOX backend: the button calls POST /api/chains/{cid}/hops/{i}/next
// (chains_model.next_set_node + the manual replace path), the hop switches, a toast names the new node.
test.describe.configure({ mode: "serial" });

test.beforeAll(async ({ request }) => {
  const meta = (await (await request.get("/api/state")).json()).meta ?? {};
  if (meta.sandbox !== true || (meta.mode && meta.mode !== "sandbox"))
    throw new Error(`backend is not in sandbox mode: ${JSON.stringify(meta)}`);
});

test("hop next: endpoint + button (shown only with favorites, click -> POST .../next)", async ({ page, request }) => {
  const s = await (await request.get("/api/state")).json();
  const v: string[] = s.nodes.filter((n: { proto: string }) => n.proto === "vless").map((n: { id: string }) => n.id);
  test.skip(v.length < 3, "sandbox has fewer than 3 VLESS nodes");
  const set = await (await request.post("/api/sets", { data: { name: "E2E next", types: ["vless"], proxies: v.slice(0, 3) } })).json();
  const ch = await (await request.post("/api/chains", { data: { name: "E2E next", hops: [{ kind: "proxy", ref: v[0] }, { kind: "proxy", ref: v[1] }] } })).json();
  try {
    // no favorites on the hop: 409, no button
    const r0 = await request.post(`/api/chains/${ch.id}/hops/1/next`);
    expect(r0.status()).toBe(409);
    expect(typeof (await r0.json()).detail).toBe("string");
    await open(page, "");
    await selectChain(page, ch.id);
    await expect(L(page).hops()).toHaveCount(2);
    await expect(page.getByTestId("hop-next")).toHaveCount(0);
    // bind the set to hop 2 (exit) -> the button appears on that hop only
    expect((await request.post(`/api/chains/${ch.id}/hops/1/sets`, { data: { set_ids: [set.id] } })).status()).toBe(200);
    await page.reload();
    await selectChain(page, ch.id);
    await expect(L(page).hop(1).getByTestId("hop-next")).toBeVisible();
    await expect(L(page).hop(0).getByTestId("hop-next")).toHaveCount(0);
    const before = (await (await request.get("/api/state")).json()).chains.find((c: { id: string }) => c.id === ch.id).hops[1].ref;
    const [req, res] = await Promise.all([
      page.waitForRequest((q) => q.method() === "POST" && q.url().endsWith(`/api/chains/${ch.id}/hops/1/next`)),
      page.waitForResponse((q) => q.url().endsWith(`/api/chains/${ch.id}/hops/1/next`)),
      L(page).hop(1).getByTestId("hop-next").click(),
    ]);
    expect(req).toBeTruthy();
    if (res.status() === 200) {
      const j = await res.json();
      expect(j.picked).not.toBe(before);
      expect(v.slice(0, 3)).toContain(j.picked);
      expect(j.hops[1].sets).toEqual([set.id]);
      await expect(page.getByText(/следующий узел из избранного/).first()).toBeVisible();
    } else {
      expect(res.status()).toBe(409);                    // no other fitting proxy in the sandbox: an error toast
      await expect(page.getByText((await res.json()).detail).first()).toBeVisible();
    }
  } finally {
    await request.delete(`/api/chains/${ch.id}`);
    await request.delete(`/api/sets/${set.id}`);
  }
});
