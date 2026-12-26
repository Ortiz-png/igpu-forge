# igpu-forge v0.4.0

Orquestador externo, modular y 100% reversible para optimizar rendimiento, estabilidad termica y experiencia de juego en laptops con graficos integrados (iGPU) en Windows 10/11 64-bit, sin inyectar DLLs ni modificar ejecutables o partidas guardadas.

## Novedades v0.4.0 (Control Hibrido P-cores vs E-cores + EPP + Agente de Fondo EcoQoS)
- **Control Hibrido Real Separado de P-cores (`Class 1`) vs E-cores (`Class 0`) + EPP (`PERFEPP`/`PERFEPP1`):**
  Usa **8 controles oficiales de `powercfg`** (cero Ring-0, degradacion elegante en CPUs no hibridos como AMD):
  1. `PROCTHROTTLEMAX` (E-cores / Class 0 %)
  2. `PROCTHROTTLEMAX1` (P-cores / Class 1 %)
  3. `PROCFREQMAX` (Frecuencia max. E-cores MHz)
  4. `PROCFREQMAX1` (Frecuencia max. P-cores MHz)
  5. `PERFEPP` (Energy Performance Preference E-cores, 0-100 %)
  6. `PERFEPP1` (Energy Performance Preference P-cores, 0-100 %)
  7. `PERFBOOSTMODE` (Politica de Turbo Boost)
  8. `Intel(R) Graphics Power Plan` (0=Battery, 1=Balanced, 2=Max Performance)
- **Modo estrella `--thermal tdp-gpu` (reparto hibrido CPU -> iGPU en `mid-24gb-flex`):**
  - E-cores (fondo): `1500 MHz`, `70%`, `PERFEPP=80` (alta eficiencia)
  - P-cores (juego): `2500 MHz`, `85%`, `PERFEPP1=55`, `PERFBOOSTMODE=3` (boost eficiente controlado)
  - iGPU: `Intel GFX Power=2` (Max Performance), `NIS`, `sharpness=0.35`, limitador FPS activo.
- **Modo `--thermal cool` (ultra frio):** E-cores `1400 MHz / 65% / EPP=85`, P-cores `2100 MHz / 78% / EPP=70`, `PERFBOOSTMODE=0`, `Intel GFX=1`.
- **Modo `--thermal smart`:** E-cores `1800 MHz / 82% / EPP=70`, P-cores `3100 MHz / 92% / EPP=45`, `PERFBOOSTMODE=3`, `Intel GFX=2`.
- **Agente de Fondo (`BackgroundHardwareAgent`, activo por defecto salvo `--safe` o `--no-bg-agent`):**
  - Ancla procesos no esenciales en segundo plano a los **E-cores (EcoQoS)** y libera RAM para mantener el juego dentro de la zona **Dual-Channel Flex Mode (<= 16 GB)**.
  - Durante el bucle en vivo, si la RAM supera el techo Dual-Channel (`in_dual_channel_zone == False`), ejecuta un recorte seguro de RAM en procesos de fondo (con cooldown de 45s y sin tocar jamas el juego).
  - Restaura automaticamente todos los procesos de fondo al terminar (garantizado en `finally`, incluso con `Ctrl+C`).
- **Gobernador Termico en vivo + Preflight RAM Flex Mode + Diagnostico automatico (`diagnose`).**

## Principios de seguridad
- **Cero inyeccion:** usa **Magpie v0.13.0** (compositor externo por Desktop Duplication / WGC) y **PresentMon v2.6.1** (ETW externo sin hooks).
- **Cero Ring-0 / MSR:** todo control energetico y termico usa exclusivamente `powercfg` oficial de Windows (`/qh` para lectura de GUIDs ocultos, `/setacvalueindex`/`/setdcvalueindex` + `/setactive` para aplicacion y restauracion).
- **Cero modificacion de juegos:** nunca toca archivos `.exe`, `.dll`, `.sys` ni partidas guardadas.
- **Reversion en un paso (<2s):** toda sesion crea un snapshot atomico en `state/session_snapshot.json`, lanza un watchdog en PowerShell y revierte los **8 parametros de energia**, configuracion, procesos de fondo y Magpie con `igpu-forge.cmd restore`.
- **Cero dependencias pip:** funciona directamente con Python 3.12+ (stdlib puro) y Windows PowerShell 5.1.

## Uso rapido (sin instalar nada globalmente)

```cmd
:: 1. Ver hardware detectado (incl. Flex Mode), 8 controles de energia hibrida, perfil y backends
igpu-forge.cmd status

:: 2. Descargar Magpie portable y PresentMon CLI en vendor/ (idempotente)
igpu-forge.cmd bootstrap

:: 3. Iniciar sesion en modo estrella tdp-gpu (reparto hibrido P/E-core + EcoQoS + rollback)
igpu-forge.cmd start --thermal tdp-gpu --process MiJuego.exe

:: 3b. Juegos 3D pesados (AAA / HDRP): Modo Frio + 648p/720p + NIS + 30 FPS cap
igpu-forge.cmd start --thermal cool --preset heavy --process SonsOfTheForest.exe

:: 3c. Otros modos o desactivar agente de fondo / Magpie
igpu-forge.cmd start --thermal smart --no-upscaler
igpu-forge.cmd start --thermal tdp-gpu --no-bg-agent

:: Modo seguro (solo telemetria, sin tocar energia, agente de fondo ni Magpie)
igpu-forge.cmd start --safe --duration 60

:: 4. Diagnosticar la ultima sesion o un archivo .jsonl existente
igpu-forge.cmd diagnose
igpu-forge.cmd diagnose --session telemetry\sess-20261226-010000.jsonl

:: 5. Reversion manual en un paso (idempotente)
igpu-forge.cmd restore

:: 6. Registrar feedback humano y generar ajuste recomendado para la proxima iteracion
igpu-forge.cmd feedback --text "Se ve un poco borroso en movimiento pero va fluido sin tirones"
```

## Flujo recomendado durante una sesion
1. Ejecuta `igpu-forge.cmd start --thermal tdp-gpu` (o `--thermal cool --preset heavy` para juegos 3D AAA).
2. Revisa el aviso **Preflight RAM Flex Mode** y el resumen del **Agente de fondo (EcoQoS + RAM recuperada)**.
3. Abre el juego en **modo ventana** a la resolucion indicada (`1152x648`, `1280x720` o `1366x768`), o usa `--no-upscaler` si el juego ya incluye FSR 2/3 o XeSS nativo.
4. Con la ventana del juego enfocada, presiona **`Alt+Shift+A`** para activar el escalado externo de Magpie.
5. Al presionar `Ctrl+C` o finalizar `--duration`, `igpu-forge` restaura los procesos de fondo, guarda telemetria + diagnostico y revierte automaticamente los **8 controles de energia** y Magpie.

## Arquitectura y estructura
- `igpu-forge.cmd`: lanzador raiz Windows.
- `profiles/hardware/`: perfiles `entry-low-vram`, `mid-24gb-flex`, `high-modern-apu` con bloques hibridos `thermal_modes` (`cool`, `tdp-gpu`, `smart`, `balanced`, `perf`).
- `profiles/games/`: esquema y recetas seguras (`generic-borderless-768p`, `heavy-3d-cool`, `max-visual-native`).
- `scripts/win/`: automatizacion PowerShell 5.1 (`probe_hw`, `power_ctl`, `window_ctl`, `watchdog_restore`, `bootstrap_tools`).
- `src/igpu_forge/`:
  - `core/`: `models`, `profile_engine`, `transaction`, `background_agent`, `config_patcher`, `telemetry_bus`, `thermal_governor`, `feedback_engine`.
  - `adapters/`: `platform/win32`, `upscaler/magpie`, `telemetry/presentmon`, `telemetry/win_perf`.
  - `cli.py`: comandos `status`, `bootstrap`, `start`, `diagnose`, `restore`, `feedback`.
- `tests/`: pruebas unitarias (`python -m unittest discover -s tests -p "test_*.py"`).
