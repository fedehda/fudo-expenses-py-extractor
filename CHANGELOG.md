# Changelog

All notable changes to **FudoExtractor** are documented in this file.

## [2.5.11] - 2026-12-31
### Added
- **Filters & live refresh in Price Increase Alerts (`Alertas de Aumento`)**: Added product search, searchable provider filter (`ComboboxBuscable`), period selector, threshold spinbox with live refresh, `Omitir posibles errores de escala (×100 / ×1000)` toggle (on by default), `Limpiar` / `Refrescar` / `Auditar ×100` buttons, summary bar, and double-click jump to **Histórico de Precios**.
- Added `Memoria.clasificar_alertas_aumento()` and `detectar_factor_escala_probable()` (`fudo/precios.py`).
- Added unit tests in `pruebas/unit/test_alertas_aumento.py`.

### Fixed
- **Exclude `×100` / `×1000` scale errors from price-increase alerts**: Removed the `p_min < 100.0` restriction in `_filtrar_outliers_escala()` for 2-purchase products, excluded scale jumps in `consultar_alertas_aumento()`, sidebar badge counts, and Excel exports (`Alertas de Aumento` sheet).
- **Auto-refresh alerts on price edits**: `_cargar_datos_precios()` and `_escalar_articulo_seleccionado()` now automatically refresh `Alertas de Aumento` and its provider list/badge after editing, scaling, deleting, unifying, or auditing prices.

## [2.5.10] - 2026-12-26
### Fixed
- **Fudo API `PATCH` JSON:API resource type**: Updated `ClienteFudoAPI.actualizar_item_stock` to send PascalCase singular `data.type` (`"Product"` / `"Ingredient"`) instead of lowercase (`"product"` / `"ingredient"`), matching Fudo API validation (`HTTP 400: property '/data/type' is not one of: ["Product"]`). Also aligned the mock response and regression tests in `pruebas/unit/test_fudo_api_inventario.py`.

## [2.5.9] - 2026-12-26
### Fixed
- **Fudo API `PATCH` stock update (`HTTP 400: root is missing required keys: data`)**: Switched `ClienteFudoAPI.actualizar_item_stock` to send `Content-Type: application/json` and `Accept: application/json` first (with automatic fallback retry to `application/vnd.api+json` on `HTTP 415` or missing-`data` / media-type `400`), added `ensure_ascii=True` JSON encoding in `_request_json` for Windows `curl.exe` compatibility, and included the used `Content-Type` in error messages.
- Updated `pruebas/unit/test_fudo_api_inventario.py` to strictly verify `Content-Type: application/json`, payload structure, and `HTTP 415` fallback.

## [2.5.8] - 2026-12-26
### Added
- **Searchable dropdowns for providers & articles (`ComboboxBuscable`)**: Added `fudo/combobox_buscable.py` with accent- and case-insensitive substring/multi-word search, ranked results, modal-safe floating suggestion popup (`place()` + `lift()`), keyboard navigation, and `permitir_nuevo=False` support replacing `state="readonly"` filters.
- **Provider search**: Enabled live search across batch provider, training provider, price-history provider filter, provider card selector, historical article editor, review popup, edit-receipt dialog, calendar provider filter, article-frequency provider filter, and rule action values.
- **Article & Fudo item search**: Added `Memoria.listar_nombres_articulos()` and enabled live search in ticket line-item editing (`editor_articulos.py`), historical article editing (`gui.py`), Fudo stock-mapping dialog, and physical stock-count selector (`tab_inventario.py`).
- Added unit tests in `pruebas/unit/test_combobox_buscable.py`.

## [2.5.7] - 2026-12-25
### Added
- **Non-destructive automatic image rotation**: Added `rotacion_grados` (`0` / `90` / `180` / `270` clockwise) across `ExtraccionComprobante` (`fudo/esquema.py`), AI prompt (`fudo/extractores.py`), `normalizar_rotacion_grados` / `detectar_rotacion_local` Tesseract OSD fallback (`fudo/imagen.py`), SQLite migration & helpers (`fudo/memoria.py`), and `RouterTickets` (`fudo/router.py`), preserving original file SHA-256 hashes for duplicate detection.
- **Viewer auto-rotation & manual controls**: Updated `VisorComprobanteFrame` (`fudo/visor_comprobante.py`) with `↺` (`-90°`), `↻` (`+90°`), and `🧭 Auto` buttons, rotated-dimension zoom handling, and automatic persistence wired into `fudo/popup_revision.py` and `fudo/tab_historial.py` (`DialogoEditarComprobante`).
- Added unit tests in `pruebas/unit/test_rotacion_imagen.py`.

## [2.5.6] - 2026-12-23
### Added
- **Scale-difference detection in Fudo reconciliation**: `conciliar_comprobantes_con_fudo` now performs a second pass to detect `×10`/`×100`/`×1000` (and `÷10`/`÷100`/`÷1000`) mismatches with the same date and provider/receipt number, placing them in `posibles_escala` instead of `faltantes`.
- **Interactive local amount correction**: Added a **Posible escala** tab in `fudo/tab_historial.py` (auto-selected when no real missing tickets remain) with buttons to fix the selected receipt or all flagged receipts in `memoria.db` (reusing `Memoria.escalar_comprobante`, scaling both the receipt total and its line items).
- Added unit test `test_conciliar_detecta_posibles_diferencias_de_escala` in `pruebas/unit/test_recuperacion_y_conciliacion.py`.

## [2.5.5] - 2026-12-23
### Fixed
- **Fudo `/expenses` sparse fieldsets & amount parsing**: Updated `ClienteFudoAPI.listar_gastos` to request `fields[expense]`/`fields[expenses]`/`fields[provider]`/`fields[expenseCategory]`, retry automatically when Fudo returns HTTP 400/422 or ID-only records without date/amount, fall back to `/providers` for missing provider names, handle negative/localized string amounts (`_a_monto_gasto`), and support additional field aliases.
### Added
- **Reconciliation diagnostics UI**: Added field coverage summary (`Con fecha`, `Con monto > 0`, `Con proveedor`, `Con nro`), 3-tab dialog (**Faltantes en Fudo**, **Leídos de Fudo**, **Coincidentes**), and **🔎 Ver diagnóstico JSON** popup in `fudo/tab_historial.py`.
- Added unit tests for ID-only retry, negative/localized amounts, provider fallback, and diagnostics.

## [2.5.4] - 2026-12-23
### Changed
- **Hide console window**: Set `console=False` in `FudoExtractor.spec` and switched `iniciar_gui.bat` to `pythonw.exe`/`pythonw` so only the GUI window opens.
### Added
- Added `CHANGELOG.md`.

## [2.5.3] - 2026-12-23
### Fixed
- **Fudo API pagination**: Continued paginating with `page[number]=2, 3, ...` in `ClienteFudoAPI._get_paginado` when `links.next` is omitted and a full page (`page[size]`) is returned (previously stopped at the first 250 expenses).

## [2.5.2] - 2026-12-23
### Changed
- **30-day expense lookup cap**: `ClienteFudoAPI.listar_gastos` now defaults to and caps lookups at the last 30 days (`dias_atras_max=30`) instead of scanning all historical expenses.

## [2.5.1] - 2026-12-23
### Improved
- **Fudo expenses query & diagnostics**: Added `filter[date]` and `sort=-date` query attempts with automatic fallback on HTTP 400/422, increased pagination cap, and updated the reconciliation dialog header to show total expenses fetched from Fudo and warn when `[MODO MOCK]` is active.

## [2.5.0] - 2026-12-23
### Added
- **Unfinished batch recovery**:
  - Added `lotes_ejecucion` tracking table and helpers in `fudo/memoria.py` (`iniciar_lote`, `actualizar_progreso_lote`, `finalizar_lote`, `descartar_lote_incompleto`, `obtener_ultimo_lote_incompleto`, `listar_comprobantes_lote`).
  - GUI (`fudo/gui.py`) now checks for unfinished batches on startup and prompts to export a recovery Excel (`Gastos_Recuperado_<lote_id>_<HHMMSS>.xlsx`), discard the notice, or remind later.
  - CLI (`procesador.py`) tracks batch execution and prints a warning if the previous batch did not finish.
- **Fudo expense reconciliation**:
  - Added `GastoFudo`, `ClienteFudoAPI.listar_gastos`, and `conciliar_comprobantes_con_fudo` in `fudo/fudo_api.py`.
  - Added **🔍 Verificar en Fudo** button in `fudo/tab_historial.py` to compare local `memoria.db` receipts against Fudo expenses and export missing items to Excel.
- Added unit tests in `pruebas/unit/test_recuperacion_y_conciliacion.py`.

## [2.4.2]
### Added
- Order frequency memory and weekly budget planner for debt payoff.

## [2.4.1]
### Added
- Sync Fudo providers/names and alert on checking account balance mismatch.

## [2.4.0]
### Added
- Fudo API stock/inventory module and collapsible dark sidebar UI.

## [2.3.5]
### Added
- CUIT fuzzy memory matching and auto-completion.

## [2.3.4]
### Added
- Ticket product editor and current-month date converter.
