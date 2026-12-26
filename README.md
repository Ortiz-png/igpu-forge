# igpu-forge v0.6.0

Orquestador externo, modular y 100% reversible para optimizar rendimiento, estabilidad termica y experiencia de juego en laptops con graficos integrados (iGPU) en Windows 10/11 64-bit, sin inyectar DLLs ni modificar ejecutables o partidas guardadas.

## Novedades v0.6.0 (EMI RAPL Watts + Qualcomm SGSR 1-Pase + `screen-safe` + Intel IGCL)
- **Qualcomm Snapdragon Game Super Resolution v1 (`--scale-mode sgsr`):**
  - Shader HLSL de **1 pase ultra-ligero** (`SGSR.hlsl` integrado en Magpie v0.13.0) optimizado para iGPUs con presupuesto termico ajustado.
  - Mapeo automatico de `--sharpness` (`0.0..1.0`) a `EdgeSharpness` (`0.5..6.0`) con `EdgeThreshold=8.0`, mas perfil dedicado `"igpu-forge SGSR (Ultra-Frio 1-Pase)"` en `scalingModes`.
- **Modo `--thermal screen-safe` (proteccion de chasis/pantalla y consumo ultra-contenido):**
  - Activa Windows Power Overlay en eficiencia (`efficiency`), `Intel GFX Power=0`, **SGSR 1-pase** por defecto y **techo de vatios objetivo (`target_pkg_watts`)**:
    - `entry-low-vram`: `screen-safe=15W` | `cool=18W` | `tdp-gpu=20W`
    - `mid-24gb-flex`: `screen-safe=18W` | `cool=22W` | `tdp-gpu=26W`
    - `high-modern-apu`: `screen-safe=24W` | `cool=28W` | `tdp-gpu=35W`
- **Telemetria real de potencia EMI RAPL + VRAM compartida + Intel IGCL + estado Magpie:**
  - Lectura de vatios reales sin drivers Ring-0 via Windows Energy Meter Interface (EMI / RAPL): paquete (`PKG`), nucleos (`CPU`) y graficos integrados (`iGPU`), junto a **VRAM compartida** y frecuencia de GPU via **Intel IGCL** cuando esta disponible.
  - **HUD `[LIVE]` enriquecido:** muestra `VRAM <X.X>G`, `W <PKG>W(C:<CPU> G:<GPU>)` y `Magpie:ON/OFF` en tiempo real, y resumen `Potencia : PKG avg=... (pico ...) | CPU=... | iGPU=... | VRAM compartida pico=...` al cerrar sesion y en `diagnose`.
- **Gobernador Termico con Step-Down real de P-cores (`PROCFREQMAX1` + `PROCTHROTTLEMAX1`) y techo `target_pkg_watts`:**
  - Reduce progresivamente frecuencia/techo de P-cores y E-cores en caliente ante saturacion termica o exceso de vatios sostenido, manteniendo intacto `previous_power` para rollback exacto al salir.

## Capacidades base (v0.4.0 - v0.6.0)
- **Control Hibrido Real Separado de P-cores (`Class 1`) vs E-cores (`Class 0`) + EPP (`PERFEPP`/`PERFEPP1`):**
  Usa **8 controles oficiales de `powercfg`** (cero Ring-0, degradacion elegante en CPUs no hibridos como AMD):
  1. `PROCTHROTTLEMAX` (E-cores / Class 0 %)
  2. `PROCTHROTTLEMAX1` (P-cores / Class 1 %)
  3. `PROCFREQMAX` (Frecuencia max. E-cores MHz)
  4. `PROCFREQMAX1` (Frecuencia max. P-cores MHz)
  5. `PERFEPP` (Energy Performance Preference E-cores, 0-100 %)
  6. `PERFEPP1` (Energy Performance Preference P-cores, 0-100 %)
  7. `PERFBOOSTMODE` (Politica de Turbo Boost)
  8. `Intel(R) Graphics Power Plan` (0=Battery, 1=Balanced, 2=Max Performance) + Windows Power Overlay
- **Modos termicos incluidos (`mid-24gb-flex`):**
  - `--thermal screen-safe`: Power Overlay `efficiency`, E-cores `1300 MHz / 65% / EPP=90`, P-cores `2000 MHz / 75% / EPP=75`, `Intel GFX=0`, `SGSR`, techo `18W`.
  - `--thermal cool`: E-cores `1400 MHz / 65% / EPP=85`, P-cores `2100 MHz / 78% / EPP=70`, `PERFBOOSTMODE=0`, `Intel GFX=1`, `NIS`, techo `22W`.
  - `--thermal tdp-gpu`: E-cores `1500 MHz / 70% / EPP=80`, P-cores `2500 MHz / 85% / EPP=55`, `PERFBOOSTMODE=3`, `Intel GFX=2`, `NIS`, techo `26W`.
  - `--thermal smart`: E-cores `1800 MHz / 82% / EPP=70`, P-cores `3100 MHz / 92% / EPP=45`, `PERFBOOSTMODE=3`, `Intel GFX=2`, `FSR1`.
  - `--thermal balanced` / `--thermal perf`: sin limite de frecuencia en MHz para maximo empuje bajo supervision del gobernador.
- **Agente de Fondo (`BackgroundHardwareAgent`, activo por defecto salvo `--safe` o `--no-bg-agent`):**
  - Ancla procesos no esenciales en segundo plano a los **E-cores (EcoQoS)** y libera RAM para mantener el juego dentro de la zona **Dual-Channel Flex Mode (<= 16 GB)**.
  - Durante el bucle en vivo, si la RAM supera el techo Dual-Channel (`in_dual_channel_zone == False`), ejecuta un recorte seguro de RAM en procesos de fondo (con cooldown de 45s y sin tocar jamas el juego).
  - Restaura automaticamente todos los procesos de fondo al terminar (garantizado en `finally`, incluso con `Ctrl+C`).
- **Preflight RAM Flex Mode + Diagnostico automatico (`diagnose`) + Motor de Feedback (`feedback`).**

## Principios de seguridad
- **Cero inyeccion:** usa **Magpie v0.13.0** (compositor externo por Desktop Duplication / WGC) y **PresentMon v2.6.1** (ETW externo sin hooks).
- **Cero Ring-0 / MSR:** todo control energetico y termico usa exclusivamente `powercfg` oficial de Windows (`/qh` para lectura de GUIDs ocultos, `/setacvalueindex`/`/setdcvalueindex` + `/setactive` para aplicacion y restauracion) y telemetria oficial (EMI RAPL, WinPerf, Intel IGCL).
- **Cero modificacion de juegos:** nunca toca archivos `.exe`, `.dll`, `.sys` ni partidas guardadas.
- **Reversion en un paso (<2s):** toda sesion crea un snapshot atomico en `state/session_snapshot.json`, lanza un watchdog en PowerShell y revierte todos los parametros de energia, configuracion, procesos de fondo y Magpie con `igpu-forge.cmd restore`.
- **Cero dependencias pip:** funciona directamente con Python 3.12+ (stdlib puro) y Windows PowerShell 5.1.

## Uso rapido (sin instalar nada globalmente)

```cmd
:: 1. Ver hardware detectado (incl. Flex Mode), controles de energia hibrida, perfil y backends
igpu-forge.cmd status --thermal screen-safe

:: 2. Descargar Magpie portable y PresentMon CLI en vendor/ (idempotente)
igpu-forge.cmd bootstrap

:: 3. Iniciar sesion en modo ultra-frio screen-safe (SGSR 1-pase + techo 18W + rollback)
igpu-forge.cmd start --thermal screen-safe --process MiJuego.exe

:: 3b. Modo estrella tdp-gpu (reparto hibrido P/E-core -> iGPU + techo 26W + EcoQoS)
igpu-forge.cmd start --thermal tdp-gpu --process MiJuego.exe

:: 3c. Juegos 3D pesados (AAA / HDRP): Modo Frio + 648p/720p + SGSR/NIS + 30 FPS cap
igpu-forge.cmd start --thermal cool --preset heavy --scale-mode sgsr --process SonsOfTheForest.exe

:: 3d. Otros modos o desactivar agente de fondo / Magpie
igpu-forge.cmd start --thermal smart --no-upscaler
igpu-forge.cmd start --thermal tdp-gpu --no-bg-agent

:: Modo seguro (solo telemetria, sin tocar energia, agente de fondo ni Magpie)
igpu-forge.cmd start --safe --duration 60

:: 4. Diagnosticar la ultima sesion o un archivo .jsonl existente (incluye resumen de Vatios y VRAM)
igpu-forge.cmd diagnose
igpu-forge.cmd diagnose --session telemetry\sess-20261226-010000.jsonl

:: 5. Reversion manual en un paso (idempotente)
igpu-forge.cmd restore

:: 6. Registrar feedback humano y generar ajuste recomendado para la proxima iteracion
igpu-forge.cmd feedback --text "Se ve un poco borroso en movimiento pero va fluido sin tirones"
```

## Flujo recomendado durante una sesion
1. Ejecuta `igpu-forge.cmd start --thermal screen-safe` (ultra-frio con SGSR 1-pase) o `--thermal tdp-gpu` (mayor rendimiento iGPU).
2. Revisa el aviso **Preflight RAM Flex Mode** y el resumen del **Agente de fondo (EcoQoS + RAM recuperada)**.
3. Abre el juego en **modo ventana** a la resolucion indicada (`1152x648`, `1280x720` o `1366x768`), o usa `--no-upscaler` si el juego ya incluye FSR 2/3 o XeSS nativo.
4. Con la ventana del juego enfocada, presiona **`Alt+Shift+A`** para activar el escalado externo de Magpie (el HUD `[LIVE]` confirmara `Magpie:ON`).
5. Al presionar `Ctrl+C` o finalizar `--duration`, `igpu-forge` restaura los procesos de fondo, guarda telemetria + diagnostico (con resumen de vatios PKG/CPU/iGPU y VRAM compartida) y revierte automaticamente los controles de energia y Magpie.

## Arquitectura y estructura
- `igpu-forge.cmd`: lanzador raiz Windows.
- `profiles/hardware/`: perfiles `entry-low-vram`, `mid-24gb-flex`, `high-modern-apu` con bloques hibridos `thermal_modes` (`screen-safe`, `cool`, `tdp-gpu`, `smart`, `balanced`, `perf`) y techos `target_pkg_watts`.
- `profiles/games/`: esquema y recetas seguras (`generic-borderless-768p`, `heavy-3d-cool`, `max-visual-native`).
- `scripts/win/`: automatizacion PowerShell 5.1 (`probe_hw`, `power_ctl`, `window_ctl`, `watchdog_restore`, `bootstrap_tools`).
- `src/igpu_forge/`:
  - `core/`: `models`, `profile_engine`, `transaction`, `background_agent`, `config_patcher`, `telemetry_bus`, `thermal_governor`, `feedback_engine`.
  - `adapters/`: `platform/win32`, `upscaler/magpie` (SGSR, FSR1, NIS, CAS, Lanczos), `telemetry/presentmon`, `telemetry/win_perf` (EMI RAPL + VRAM compartida), `telemetry/intel_igcl`.
  - `cli.py`: comandos `status`, `bootstrap`, `start`, `diagnose`, `restore`, `feedback`.
- `tests/`: pruebas unitarias (`python -m unittest discover -s tests -p "test_*.py"`).

## Hoja de ruta (v0.7+)
- **AMD ADLX (`adapters/telemetry/amd_adlx.py`):** telemetria nativa de frecuencia, temperatura de junction y consumo en APUs Ryzen Radeon 680M/780M/890M sin drivers Ring-0.
- **Linux / SteamOS Gamescope (`adapters/upscaler/gamescope.py` + `adapters/platform/linux.py`):** soporte de compositor Wayland externo (`gamescope` con FSR/NIS/SGSR), lectura de `hwmon`/RAPL en sysfs y reversion limpia de perfiles `powerprofilesctl`.
