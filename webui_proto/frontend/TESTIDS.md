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
| `chain-row` | a chain card; attribute `data-chain="<cid>"` |
| `chain-check` | checkbox on a card (select mode only) |
| `select-bar` | select mode bar |
| `btn-select-sp` | "Выделить цепочки SystemProfile" |
| `btn-select-std` | "Включить Стандарт. отказоустойчивость" (for the checked chains) |

## Chain detail
| testid | what |
|---|---|
| `chain-detail`, `chain-title`, `chain-total` | the pane, its name (dblclick = rename), the "Итог:" state text |
| `btn-start` / `btn-stop`, `switch-auto`, `btn-check`, `btn-chrome`, `btn-clone` | header actions |
| `btn-apps` | "App.exe · N" -> `apps-page` |
| `btn-chain-menu` | ⋯ menu: `menu-sub-add`, `menu-standard`, `menu-delete` |
| `switch-standard` | "Стандартная отказоустойчивость (3 цепи)" (off -> `dlg-confirm-std-off`) |
| `btn-sub-add` | "＋ Сабцепочка" |
| `btn-add-left`, `btn-add-right` | (+) on the graph |
| `hop-card` | hop card on the graph (`data-hop="<index>"`); click = popover `hop-panel`, right click = context menu |
| `hop-globe` | 🌐 on a hop card |
| `hop-nested` | nested-chain link on a hop card (click = select that chain) |
| `hop-row` | hop row in the table; `hop-row-globe`, `hop-row-nested`, `hop-row-menu` (⋯ -> `hop-panel`) |

## Hop panel (`hop-panel`)
`btn-hop-globe`, `hop-nested-link`, `hop-flag-socket`, `hop-flag-fast`, `hop-flag-reserve` (on -> `dlg-reserve`),
`hop-flag-lock`, `btn-hop-mode-proxy` ("● Один прокси"), `btn-hop-mode-sets` ("⭐ Наборы…" -> `dlg-sets-pick`),
`btn-hop-stop-node` ("Остановить узел :port (тот же ключ WG)"), `btn-hop-replace`, `btn-hop-delete` (-> `dlg-confirm-hop-delete`).

## Service On-Bridge chain: bridge panel (`bridge-panel`, hop 1 of a service chain)
`btn-bridge-group`, `btn-bridge-sets` (-> `dlg-sets-pick`), `btn-bridge-add-sets`, `btn-bridge-remove-set`,
`bridge-item` (one per bridge), `btn-bridge-exclude`, `btn-bridge-include`, `btn-bridge-drop` (-> `dlg-confirm-bridge-drop`).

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
| `dlg-settings` | ⚙: `fo-sets-now`, `btn-fo-choose`, `btn-awg-dedupe` (-> `dlg-confirm-awg`) |
| `dlg-reserve` | 🛡 confirm: `reserve-nodes` (nodes that will stop), `btn-reserve-ok` |
| confirm dialogs | every confirm has `data-dialog="confirm"` and a testid: `dlg-confirm-chain-delete`, `dlg-confirm-hop-delete`, `dlg-confirm-set-delete`, `dlg-confirm-sub-delete`, `dlg-confirm-std-off`, `dlg-confirm-bridge-drop`, `dlg-confirm-app-detach`, `dlg-confirm-awg`; buttons `btn-confirm-ok`, `btn-confirm-cancel` |
