# Changelog

All notable changes to **FudoExtractor** are documented in this file.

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
