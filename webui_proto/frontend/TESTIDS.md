# data-testid of the Chains web UI (step 4)

Stable hooks for Playwright. Mock mode: `?mock=1`. Extra mock switches: `&mode=live` (badge "живые данные"),
`&moddown=1` (banner + runtime fields null), `&nullrt=1` (runtime fields null, no banner).

Mock data: chain-1 "Рабочая NL через мост и WG Европа" (standard failover, 3 units, 2 apps),
chain-2 "Стрим DE" (4 hops, reserve on hop 2, socket on hop 3), chain-3 "Резерв US" (stopped; hop 1 rides
chain-1 = nested link; hop 2 = running WG -> "Остановить узел :1262"), chain-4 "On-Bridge: PL Warsaw · WG" (service chain,
bridge panel on hop 1). Failover sets: "Быстрые мосты". AWG duplicates: 2 groups / 3 to delete.

## Header
| testid | what |
|---|---|
| `mode-badge` | badge; attribute `data-mode="live"\|"sandbox"`, text "живые данные" / "песочница" |
| `banner-mod-down` | "Служба «Цепочки» не запущена — статусы недоступны" (SSE `mod` {up:false} or meta.mod_up false) |
| `btn-select-mode` | "Выбор" toggle |
| `btn-check-all` | "Проверить все" |
| `btn-sets` | "★ Избранное" -> `dlg-sets` |
| `btn-settings` | ⚙ -> `dlg-settings` |
| `btn-theme` | dark / light |
| `btn-main` | "⌂ vless2socks" |

## Chain list (left)
| testid | what |
|---|---|
| `btn-new-chain` | "+ Новая цепочка" -> `dlg-picker` |
| `btn-list-clone`, `btn-list-rename`, `btn-list-startstop`, `btn-list-delete` | toolbar over the selected chain |
| `chain-row` | a chain card; attribute `data-chain="<cid>"`; right-click opens `chain-row-ctx` |
| `chain-row-ctx`, `chain-ctx-telegram-proxy` | right-click context menu on a chain card and its `✈ Telegram Proxy` checkbox item |
| `chain-tg-badge` | `✈ TelegramProxy` badge on a chain card when `telegram_proxy` is on |
| `chain-direct` | `↗` bypass badge on a chain card when `tun_bypass` is on |
| `chain-check` | checkbox on a card (select mode only) |
| `select-bar` | select mode bar |
| `btn-select-sp` | "Выделить цепочки SystemProfile" |
| `btn-select-std` | "Включить Стандарт. отказоустойчивость" (for the checked chains) |

## Chain detail
| testid | what |
|---|---|
| `chain-detail`, `chain-title`, `chain-total`, `chain-detail-direct`, `chain-detail-bridgeless`, `chain-detail-tg` | the pane, its name (dblclick = rename), the "Итог:" state text, `↗ Напрямую, мимо TUN` subtitle badge when `tun_bypass` is on, `без моста` subtitle badge when `bridgeless` is on, `✈ TelegramProxy` subtitle badge when `telegram_proxy` is on |
| `btn-start` / `btn-stop`, `switch-auto`, `btn-check`, `btn-chrome`, `btn-clone` | header actions |
| `btn-main-set-tun`, `btn-main-set-chains` | quick role buttons on Main Node 1 / 2 detail header when Main Node 2 is enabled (`data-active="1"\|"0"`) |
| `systun-plaque`, `systun-onoff`, `systun-role-tun`, `systun-role-chains`, `systun-current` | Main Node plaque (`data-slot="1"\|"2"`, `data-enabled="1"\|"0"`); `systun-role-tun` ("TUN") and `systun-role-chains` ("Цепочки") shown when Main Node 2 is enabled |
| `through-main`, `switch-through-main`, `through-main-warn` | "Through Главный TUN" toggle (`data-on="1"\|"0"`, on every chain except the main node, always visible); warning icon shown when active with blockers |
| `parallel-main`, `switch-parallel-main`, `parallel-main-default`, `parallel-main-route`, `btn-parallel-reset` | "Параллельный Главный узел" toggle (`data-on="1"\|"0"`, on level 1 for any chain except the main node, always visible); `parallel-main-default` / `btn-parallel-reset` for service chains; `parallel-main-route` (`data-route`, `data-on`) for exit-node route |
| `btn-apps` | "App.exe · N" -> `apps-page` |
| `btn-chain-menu` | ⋯ menu: `menu-sub-add`, `menu-standard`, `menu-tun-bypass` (`menu-tun-bypass-note` when System TUN is off), `menu-telegram-proxy`, `menu-delete` |
| `switch-standard` | "Стандартная отказоустойчивость (3 цепи)" (off -> `dlg-confirm-std-off`) |
| `btn-sub-add` | "＋ Сабцепочка" |
| `btn-add-left`, `btn-add-right` | (+) on the graph |
| `btn-insert-between` | inline circular (+) between adjacent hops `i` and `i + 1` (`data-index="<i+1>"`) -> opens `dlg-picker` in `insert` mode (works on ordinary and service On-Bridge chains between hop 0 and exit) |
| `via-main`, `par-badge` | main node card on the graph (`data-state`, `data-chain`, `data-parallel`, `data-alive`; inside `via-main-current`, `via-main-down`) and "∥ параллельно" badge between `via-main` and hop 1 in parallel mode |
| `hop-card` | hop card on the graph (`data-hop="<index>"`, `data-carrier="@main"\|"@reserve"\|"@reserve2"` when bridgeless); click = popover `hop-panel`, right click = context menu (includes `hop-ctx-remove-bridge` / `hop-ctx-restore-bridge` on service hop 0, and `hop-ctx-telegram-proxy` for `✈ Telegram Proxy (для цепочки)`) |
| `hop-globe` | 🌐 on a hop card |
| `hop-nested` | nested-chain link on a hop card (click = select that chain) |
| `hop-row` | hop row in the table; `hop-row-globe`, `hop-row-nested`, `hop-row-menu` (⋯ -> `hop-panel`) |

## Hop panel (`hop-panel`)
`btn-hop-globe`, `hop-nested-link`, `hop-flag-socket`, `hop-flag-fast`, `hop-flag-reserve` (on -> `dlg-reserve`),
`hop-flag-lock`, `btn-hop-mode-proxy` ("● Один прокси"), `btn-hop-mode-sets` ("⭐ Наборы…" -> `dlg-sets-pick`),
`btn-hop-stop-node` ("Остановить узел :port (тот же ключ WG)"), `btn-hop-replace`, `btn-hop-delete` (-> `dlg-confirm-hop-delete`).

## Service On-Bridge chain: bridge panel (`bridge-panel`, hop 1 of a service chain)
`btn-bridge-group`, `btn-bridge-sets` (-> `dlg-sets-pick`), `btn-bridge-add-sets`, `btn-bridge-remove-set`,
`bridge-item` (one per bridge), `btn-bridge-exclude`, `btn-bridge-include`, `btn-bridge-drop` (-> `dlg-confirm-bridge-drop`),
`bridge-remove` ("Убрать мост (на Главный / Резерв)"), `bridge-restore` ("Вернуть прокси-мост", shown in bridgeless mode `data-bridgeless="1"` alongside carrier switch buttons `bridge-carrier-main` / `bridge-carrier-reserve` / `bridge-carrier-reserve2`).
Right-click menu on service hop 0: `hop-ctx-remove-bridge` (normal mode), `hop-ctx-restore-bridge` and `hop-ctx-carrier-main` / `hop-ctx-carrier-reserve` / `hop-ctx-carrier-reserve2` (bridgeless mode).

## Failover units (`units-panel`)
`unit-row` (`data-unit="<uid>"`), `btn-unit-remove` (-> `dlg-confirm-sub-delete`), `unit-hop1` (hop 1 of a sub-chain:
popover with `btn-unit-hop-replace` -> `dlg-picker` in unit mode), `unit-hop` (shared hops 2..N -> `hop-panel`).

## App.exe page (`apps-page`)
`btn-apps-back`, `btn-apps-refresh` ("Обновить"), `btn-apps-add` (menu: `btn-apps-add-name` -> `dlg-app-name` with
`app-name-input`, `btn-app-name-ok`), `app-row`, `btn-app-reveal` ("Папка"), `btn-app-detach` (-> `dlg-confirm-app-detach`).

## Dialogs
| testid | what |
|---|---|
| `dlg-picker` | node picker: `picker-kind-proxy` / `picker-kind-sets`, `picker-node`, `picker-set`, `btn-picker-sets-ok` |
| `dlg-rename` | `rename-input`, `btn-rename-save` |
| `dlg-sets` | sets manager: `set-row` (`data-set`), `btn-set-edit`, `btn-set-delete` (-> `dlg-confirm-set-delete`), `btn-set-new` |
| `dlg-set-edit` | `set-name`, `set-type-<vless\|wireguard\|amneziawg\|socks5\|openvpn>`, `btn-set-save` |
| `dlg-sets-pick` | multi-choice of sets: `sets-pick-item`, `btn-sets-pick-ok` |
| `dlg-settings` | ⚙: `systun-section`, `systun-switch`, `systun-port`, `systun-port-save`, `systun-port-error`, `systun-main2-section` (`data-enabled="1"\|"0"`), `systun-main2-switch`, `systun-port2`, `systun-port2-save`, `systun-port2-error`, `systun-tun-slot` (`systun-tun-slot-1`, `systun-tun-slot-2`, `data-active="1"\|"0"`), `systun-chains-slot` (`systun-chains-slot-1`, `systun-chains-slot-2`, `data-active="1"\|"0"`), `fo-sets-now`, `btn-fo-choose`, `btn-awg-dedupe` (-> `dlg-confirm-awg`) |
| `dlg-reserve` | 🛡 confirm: `reserve-nodes` (nodes that will stop), `btn-reserve-ok` |
| confirm dialogs | every confirm has `data-dialog="confirm"` and a testid: `dlg-confirm-chain-delete`, `dlg-confirm-hop-delete`, `dlg-confirm-set-delete`, `dlg-confirm-sub-delete`, `dlg-confirm-std-off`, `dlg-confirm-bridge-drop`, `dlg-confirm-app-detach`, `dlg-confirm-awg`; buttons `btn-confirm-ok`, `btn-confirm-cancel` |

## Reserve nodes 1 and 2 (`docs/RESERVE2_DONOR_CONTRACT.md` §1.4)
The components of "Резервный узел" (Р1, `"@reserve"`, chain-90) take a prop `slot`; "Резервный узел 2" (Р2, `"@reserve2"`,
chain-91) reuses the same testids plus `data-slot="2"` / `data-reserve-chain="2"`. For slot 1 nothing changed.
Mock switches: `?rsv2=1` (settings "reserve2" on, Р2 with one hop), `?rsv2at=<cid>:<hop>` (where `"@reserve2"` stands at start;
absent - nowhere), `?rsv2default=1` (its default_all on), `?rsv2chain=down` (Р2 stopped - its `"@reserve2"` levels dead);
with `?rsvoff=1` both reserve chains are hidden (Р2 works only under "parallel_nodes").

| testid | what |
|---|---|
| `chain-row` | `data-reserve="1"` - Р1, `data-reserve="2"` - Р2 right after Р1 (hidden while Р2 is off) |
| `rsvchain-plaque` | plaque of a reserve chain (list card, detail header): `data-slot="1"\|"2"`, `data-enabled`; inside `rsvchain-onoff`, `rsvchain-current` (both `data-slot`) |
| `rsv-plaque` | "‖ Резервный узел" next to the main node: `data-on`, `data-chain` |
| `rsv2-plaque` | "‖ Резерв 2 · вкл/выкл" next to the main node, only while settings "reserve2" is on: `data-on`, `data-chain` (click - Р2 / ⚙ when off) |
| `rsvchain-block` | block of the reserve chain detail: `data-slot`, `data-on`; `rsvchain-enabled` (`data-slot`, `data-on`) with `rsvchain-enabled-switch` (slot 2 -> `PUT /api/settings/reserve2`, disabled while "parallel_nodes" is off), `rsvchain-need-main` ("Сначала включите «Резервный узел» - общий выключатель резервов"), `rsvchain-empty`, `rsvchain-off`, `rsvchain-mode`, `rsvchain-default` (default_all of that slot), `rsvchain-where` (`data-chain`, `data-hop`, `data-unit`, `data-via`, `data-state`) with `rsvchain-where-state` / `rsvchain-where-remove`, `rsvchain-where-none`, `rsvchain-where-own`, `rsvchain-apply-row` (`data-chain`; the other reserve chain is listed too) with `rsvchain-apply-all`, `rsvchain-apply-one` -> `rsvchain-apply-menu` > `rsvchain-apply-hop` (`data-hop`), `rsvchain-apply-scheme` |
| `rsvchain-strip` | compact strip on top of the reserve chain detail: `data-slot`, `data-applied`, `data-active` |
| `rsv-node` | a reserve member card under a hop: `data-hop`, `data-sid`, `data-status`, `data-active`, `data-in-use`, `data-pool` (by default_all); a reserve chain member has `data-reserve-chain="1"\|"2"` (click - that chain), inside `rsv-in-use`, `rsv-remove`, `rsv-goto`; a proxy member - `rsv-hold`, and `rsv-sets` (`⭐ <set_names>`) when backed by favorites set(s) |
| `chain-graph` | `data-rsv` - the deepest ladder under a hop (reserves + donor), e.g. `2` with `"@reserve"` and `"@reserve2"` at one hop |
| `btn-add-par` | "＋ резерв" under a hop (`data-hop`, `data-why` when refused) -> `dlg-picker` in parallel mode |
| `picker-rsv-group` | group of reserve chains at the top of the parallel picker: `picker-node[data-reserve-chain="1"]` first, `picker-node[data-reserve-chain="2"]` second (only while settings "reserve2" is on); `data-why` / `aria-disabled="true"` when refused |
| `unit-rsv` | reserve list of a sub-chain's bridge (`data-unit`, `data-n`): `unit-rsv-chip` (`data-sid`, `data-reserve-chain`, `data-status`, `data-in-use`) with `unit-rsv-goto`, `unit-rsv-hold`, `unit-rsv-in-use`, `unit-rsv-remove`; `btn-unit-rsv-add` (-> `dlg-picker`) |
| `rsv2-section` | ⚙ of the chains, right after `rsvnodes-section`: `data-on` (stored "reserve2"), `data-main`; `rsv2-switch` (disabled while "parallel_nodes" is off), `rsv2-hint` (then the text `rc2_need_main`) |
| `mods-rsv2-row` | ⚙ of the mods (main window): `data-on`; `mods-rsv2` (switch, disabled while `mods-rsv` is off), `mods-rsv2-open` (opens Р2), `mods-rsv2-hint` |

Two reserve chains at one hop: through "＋ резерв" a hop (and a sub-chain's list) takes up to two - `"@reserve"` and
`"@reserve2"`; after one of them the picker still offers the other, both `rsv-node` stand in the ladder (stored order).
Refused (`data-why`, 409 on the API): the same id twice ("уже резерв этого звена" / "Резервный узел 2 уже стоит резервом
этого звена"), a reserve chain on itself ("…не может резервировать сам себя" / "Резервный узел 2 не может быть резервом
самого себя"), a cycle - `цикл резервов: <path> - такой резерв никогда не поднимется`: Р1 and Р2 may reserve each other
only one way (Р2 holds `"@reserve"` -> `"@reserve2"` refused at Р1 and vice versa); "Применить ко всем" with such a hop
shows the refusal as an error toast. Mock: the same checks (graph of explicit lists, hops + sub-chains, edge Rk -> main
node while Rk rides it; `PATCH {tun_bypass:false}` / `{parallel_main:true}` of Rk - 409 while the main node reaches it).

## Donor out of turn (`docs/RESERVE2_DONOR_CONTRACT.md` §2.5)
Mock switches: `?donor=<cid>:<hop>[:<sid>[:<from>]]` (any other value - `chain-0:0`, the proxy `n-lv-rix` of chain-2; that
level is dead and the donor carries it), `?donorvia=1` (mode "via"), `?donoroff=1` (settings "donor_nodes" off at start).
`POST /api/sandbox/donor {cid, hop, unit?, dead}` marks a level dead / alive.

| testid | what |
|---|---|
| `donor-node` | the last card of the recipient's ladder (main node / Р1 / Р2): `data-hop`, `data-unit`, `data-sid`, `data-from`, `data-mode="member"\|"via"`, `data-status`, `data-in-use`; text "донор: <прокси> из <цепочки>", click - the donor chain; inside `donor-in-use` |
| `donor-lent` | on a hop of the donor chain: "отдан донором: <получатель>" (`data-to`, `data-sid`, `data-in-use`; click - the recipient) |
| `chain-donor` | chip on the recipient's card in the list (`data-count`) |
| `chain-lent` | chip on the donor chain's card in the list (`data-count`) |
| `rsvchain-donors` | in `rsvchain-block` of Р1 / Р2: the donors it borrowed now, rows `rsvchain-donor` (`data-hop`, `data-unit`, `data-sid`, `data-from`, `data-mode`, `data-status`) |
| `donor-section` | ⚙ of the chains: `data-on`; `donor-switch`, `donor-hint`, `donor-count` (donors now) |
| `shared-vless-section` | ⚙ of the chains, right after `donor-section` ("Общие VLESS-прокси Главного и Резервного"): `data-on`; `shared-vless-switch`, `shared-vless-hint` |
| `speed-section` | ⚙ of the chains, "Скорость обновлений" (API.md "Speed presets"): `data-preset` (stored), `data-preview` (shown on the slider), `data-pending`; `speed-slider` (range 0..3, max -> min; native `change` = release -> PUT), `speed-label` ×4 (`data-id`, `data-on`; click -> PUT), `speed-current`, `speed-preview-note`, `speed-summary` (`data-id`) with `speed-sum-{probe,reserve,observatory,front,watcher,detect,stale,excl,cpu}`, `speed-instant`, `speed-pending` / `speed-pending-text` / `btn-speed-apply` -> confirm `dlg-confirm-speed-apply` |
| `chains-advanced-section` | ⚙ of the chains, collapsible `<details>` "Расширенные настройки" before footer: `chains-advanced-toggle` (`<summary>`), `tun-tethering-section` (`data-on="1"\|"0"`), `tun-tethering-switch`, `tun-tethering-hint` |
| `mods-donor-row` | ⚙ of the mods (main window): `data-on`; `mods-donor` (switch), `mods-donor-hint` |
| `mods-shared-vless-row` | ⚙ of the mods (main window), right after `mods-donor-row`: `data-on`; `mods-shared-vless` (switch), `mods-shared-vless-hint` |

## Mod «Приложения» (#/mods/apps): ⚙ -> «Подключать к цепочке без дубля» (`docs/main/api_mod_apps.md`, 19.11.2026)
| testid | what |
|---|---|
| `apps-gear` | ⚙ in the section header (next to «Старый вид») -> the modal `apps-settings-dlg` «Настройки мода «Приложения»» |
| `apps-settings-noclone-row` | the row of the switch, `data-on` "1"/"0" (1 - without a duplicate) |
| `apps-settings-noclone` | the switch «Подключать к цепочке без дубля» (`data-state` checked/unchecked) = NOT settings `apps_chain_clone`; on by default |
| `apps-settings-noclone-hint` | its hint (on / off, On-Bridge are always copied) |
| `apps-settings-close` | «Закрыть» of the dialog |
| `apps-chooser-copy-<cid>` | «⧉ дубль» on a card of the chain chooser: choosing this ordinary chain gives the app a copy; `data-clone` - the name of the copy the app already has (none - a new one is made) |

## Overview -> TelegramProxy service group: read-only chain cards
| testid | what |
|---|---|
| `ov-chain-card-<cid>` | read-only chain card (`data-chain="<cid>"`, `data-is-chain="1"`, `data-section`, `data-running`); no node context menu / toggle / groups / sid / chrome / rename / globe / select checkbox |
| `ov-chain-open-<cid>` | «Открыть цепочку» button on `ov-chain-card-<cid>` -> opens the chain in `#/mods/chains/<cid>` |
