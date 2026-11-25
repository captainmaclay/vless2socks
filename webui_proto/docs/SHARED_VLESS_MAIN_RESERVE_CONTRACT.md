# Контракт: общие VLESS-прокси Главного и Резервных узлов (23.11.2026)

Продолжение [RESERVE_CHAIN_CONTRACT.md](RESERVE_CHAIN_CONTRACT.md) и [RESERVE2_DONOR_CONTRACT.md](RESERVE2_DONOR_CONTRACT.md).
Главный = Главный узел (System TUN), Р1 = Резервный узел 1 (`@reserve`), Р2 = Резервный узел 2 (`@reserve2`).

## 1. Настройка и границы действия
- Ключ в `settings.json`: `main_reserve_shared_vless` (`chains_model.SHARED_VLESS_KEY`), `bool`, по умолчанию `true` (нет ключа или настройки не читаются = `true`; выключает только явное `false`).
- Область действия: **только** группа `{Главный, Р1, Р2}` (`chains_model.is_main_or_reserve`) и **только** прокси протокола `vless` (`chains_model.is_vless_node`).
- Обычные цепочки, не-VLESS узлы (WireGuard, AmneziaWG, OpenVPN, SOCKS5 и т.п.) и разные единицы внутри одной цепочки остаются строго эксклюзивными — для них `bridge_holders`, `bridge_taken`, `BridgeClaims` и `free_bridge` не ослабляются.
- При выключении настройки (`false`) все активные состояния схождения и сигналов сбрасываются (`SharedVlessCoordinator.clear_all()`) и очищаются из `STATE[cid]["shared_vless"]`, а антиконкуренция возвращается к прежнему строгому режиму.

## 2. Модель (`chains_model.py`)
- Константы:
  - `SHARED_VLESS_KEY = "main_reserve_shared_vless"`
  - `SHARED_VLESS_CONVERGE_HOLD_S = 10.0` (выдержка подтверждённого e2e до начала схождения)
  - `SHARED_VLESS_STAGGER_S = 15.0` (минимальная пауза между переключениями Главного и Р1/Р2)
  - `SHARED_VLESS_SWITCH_TIMEOUT_S = 30.0` (таймаут ожидания подтверждения переключения `in_flight`)
  - `RESERVE_STABLE_SIGNAL_S = 15.0` (непрерывная устойчивая работа Р1/Р2 до отправки сигнала)
- Предикаты:
  - `main_reserve_shared_vless_enabled(get=None) -> bool`
  - `is_main_or_reserve(chain) -> bool`
  - `is_vless_node(nodes, sid) -> bool`
  - `can_share_vless(chain_a, chain_b, sid, nodes=(), enabled=None) -> bool`
- Снятие взаимного запрета для VLESS:
  - `bridge_holders(data, chain, nodes=(), shared_vless=None)`, `bridge_taken`, `pool_candidates`, `_apply_bridges`: при включённой настройке и `is_main_or_reserve(chain)` VLESS-прокси, занятые другим узлом из `{Главный, Р1, Р2}` (включая рефы сабцепочек и `hop_parallel_nodes` звена 1), не помечаются `BRIDGE_TAKEN`.
- Поиск рабочих VLESS и цели схождения:
  - `working_vless_proxies(data, states, nodes=(), skip_cid="", signaled=())` — собирает подтверждённо работающие (end-to-end `ok=True`) VLESS-прокси живых цепочек (при активном доноре `u:<uid>` / `<hop>` мёртвый собственный `ref` не отдаётся; донор отдаётся только при `ok=True`). Приоритет: просигналенные -> пиры `{Главный, Р1, Р2}` -> меньший `ms`.
  - `shared_vless_target(data, chain, index, states, nodes=(), apps_data=None, unit=None, signaled=(), skip=(), only_sids=None)` — подбирает рабочую VLESS-цель схождения для `{Главный, Р1, Р2}` с учётом `only_sids`, `hop_problem`, `geo_problem`, `watcher_hold` и признака `in_pool`.

## 3. Рантайм (`chains_shared_vless.py`, `chains_units.py`, `chains_watcher.py`)
- **Совместное владение мостами (`BridgeClaims`)**:
  - `_Claim.shared = True` для VLESS-мостов `{Главный, Р1, Р2}` при включённой настройке.
  - `BridgeClaims` (`_by_sid: dict[str, list[_Claim]]`, `holders(sid)`) допускает совместное владение одним VLESS `sid` разными цепочками из `{Главный, Р1, Р2}` без взаимного вытеснения (`R_BRIDGE_TAKEN`), сохраняя строгую эксклюзивность между единицами одной цепочки, для не-VLESS и для обычных цепочек.
  - В `Watcher._level_members` параллельные VLESS-участники звена 1 не отбрасываются из-за совместного `BridgeClaims`.
- **Стремление к рабочим VLESS при переподборе и донорах**:
  - `Units._repick`: сначала пробует `own`, затем известные рабочие/сигнализированные VLESS пула (`_preferred_vless_sids`) до полного обхода пула и ранжирует их выше сырого пинга (перед снятием killswitch всегда выполняется сквозная e2e-проба).
  - `Watcher._repick_hop1` и `_fallback_via`: ранжируют живые предпочтительные VLESS выше остальных кандидатов.
  - `Watcher._donor_assign`: сначала ищет отдельного донора (с полным `lent` — при наличии нескольких доноров Главный и Резервы берут разные); если свободных не осталось, при включённом `main_reserve_shared_vless` повторяет подбор без VLESS-доноров, отданных другим узлам `{Главный, Р1, Р2}` (не-VLESS по-прежнему не делятся).
- **Постепенное (staggered) схождение после настройки связи до конечной точки (`SharedVlessCoordinator`)**:
  - Триггеры: выход донорского VLESS в сквозной `ok=True` (`note_donor_ready`), переключение фронта Главного/Резервного на рабочую сабцепочку (`Units._switch_to` -> `_on_subchain_switch`, только при `h_new.eligible()`, без утечки мёртвого `ref` при активном доноре) и сигнал устойчивости резерва. При падении (`ok is not True`) или смене активного прокси устаревшие `_armed`-триггеры очищаются.
  - **Гейт готовности конечной точки**: схождение разрешено только когда и источник цели, и сама переключаемая цепочка уже имеют подтверждённую сквозную связь до конечной точки (`ok=True`, для цели — не меньше `SHARED_VLESS_CONVERGE_HOLD_S`).
  - **Строго по одному и с паузой**: атомарный `try_begin_switch` пропускает не более одного переключения `in_flight` среди `{Главный, Р1, Р2}` за раз. Следующий узел может переключаться только после подтверждения предыдущего (`confirm_switch`) + `SHARED_VLESS_STAGGER_S` (либо по истечении `SHARED_VLESS_SWITCH_TIMEOUT_S`).
    - Для обычной цепочки подтверждение требует свежей сквозной проверки после старта переключения (`_checked_at[cid] > started_at`) и совпадения `via` с портом цели.
    - Для front/units-цепочки `Units.converge_unit` проверяет все пулы единиц (`run.order`), пропускает `run.repicking`, для резервной единицы проверяет e2e до переключения фронта (при ошибке откатывает `ref`/`via`/claim/settings с восстановлением исходного `was_kill`, не отправляя здоровую резервную единицу в blackhole), а для solo-единицы сбрасывает `h.ok = None` / `ur.probed_at = None` для обязательной свежей e2e-пробы.
  - В параллельном `Watcher.step()` перед `_shared_vless_signals` и `_shared_vless_converge` `data` перечитывается с диска после `_run_parallel`.
- **Сигнал устойчивости Резервных узлов (`reserve_stable_signal`)**:
  - Когда Р1 или Р2 непрерывно держит построенную рабочую цепочку (`running=True`, сквозной `ok=True`, все звенья `True` / активная единица `eligible`) на рабочем VLESS в течение `RESERVE_STABLE_SIGNAL_S` (любой сбой сбрасывает таймер и отзывает сигнал), отправляется сигнал (`reason=reserve_stable_signal`):
    - **Донорам**: снимаются bad-метки прокси (`_bad_bridges`, `_donor_bad`), сбрасывается `_donor_none_at`, у лежащих/в backoff Главного и Р1/Р2 очищается `_retry_at` и выставляется `_force` + `wake()`.
    - **Сабцепочкам**: у всех запущенных `Units` группы `{Главный, Р1, Р2}` очищается bad-метка этого `sid`, пробуждаются спящие потоки переподбора (`Units.wake_repicks` через `repick_events`) и `run.kick` (плюс `_start_repick` для единиц в killswitch), чтобы сабцепочки и доноры немедленно получили реальный работоспособный VLESS-прокси.
- **Диагностика (`STATE[cid]["shared_vless"]`)**:
  - Опциональный dict (`None`, если неактивно): `{stable_since, signaled_at, signaled_sid, converging_to, state}` (метки времени — ISO-строки `now_text()`).
  - Формат `STATE[cid]["donor"]` не меняется.

## 4. API, SSE и UI
| Метод / элемент | Контракт |
|---|---|
| `GET /api/state` | + `main_reserve_shared_vless: bool` (по умолчанию `true`) |
| `GET /api/settings/main_reserve_shared_vless` | `{"enabled": bool}` |
| `PUT /api/settings/main_reserve_shared_vless` | `{"enabled": bool}` -> `{"enabled": bool}`; 422 на не-bool (`"yes"`, `1`, `{}`, `null`) |
| `Chain.shared_vless` | `{stable_since, signaled_at, signaled_sid, converging_to, state} \| null` (ISO-строки сохраняются в `runtime.shared_vless_state`) |
| SSE `status` / `changed` | `status` несёт `shared_vless`; смена `main_reserve_shared_vless` меняет fingerprint и шлёт `changed` |
| `POST /api/sandbox/reset` | сбрасывает `main_reserve_shared_vless` в `true` (а также `chains_speed_preset` в `"max"`) и очищает mock `shared_vless` |
| ⚙ окна Цепочек (`Settings.tsx`) | `shared-vless-section` (`data-on`), `shared-vless-switch`, `shared-vless-hint` |
| ⚙ ряда модов (`main/mods/index.tsx`) | `mods-shared-vless-row` (`data-on`), `mods-shared-vless`, `mods-shared-vless-hint` |

## 5. Тесты
- Модель: `webui_proto/backend/test_shared_vless_model.py` (подключён в `test_api.py`).
- Рантайм / Watcher / Units: `webui_proto/backend/test_shared_vless_watcher.py` (подключён в `test_api.py`).
- API: `webui_proto/backend/test_api.py` (`test_shared_vless_settings_state_and_sharing`).
- E2E (sandbox): `webui_proto/e2e/tests/api.shared_vless.spec.ts`.
