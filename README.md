# igpu-forge v0.2.0

Orquestador externo, modular y 100% reversible para optimizar rendimiento, estabilidad termica y experiencia de juego en laptops con graficos integrados (iGPU) en Windows 10/11 64-bit, sin inyectar DLLs ni modificar ejecutables o partidas guardadas.

## Novedades v0.2.0 (Modo Frio + Control Termico Real + Monitor en Vivo)
- **Modo Frio por defecto (`--thermal cool`):** reduce calor sostenido y ruido de ventilador usando 4 controles estandar de `powercfg` (cero Ring-0):
  - `PERFBOOSTMODE=0` (apaga Turbo Boost agresivo que dispara picos termicos hacia la pantalla)
  - `PROCTHROTTLEMAX=80%`
  - `PROCFREQMAX=2300 MHz`
  - `Intel(R) Graphics Power Plan=1` (Balanced; omitido automaticamente en equipos AMD sin error)
  - Escalador **NIS** (1 pase FP16, menor carga GPU que FSR 1.0) y **limitador de FPS de Magpie** activado.
- **Preset pesado 3D (`--preset heavy`):** carga `profiles/games/heavy-3d-cool.json` (`1152x648` / `720p`, `NIS`, `sharpness=0.35`, `30 FPS` estables, Modo Frio) ideal para juegos AAA/HDRP exigentes (ej. *Sons Of The Forest*).
- **Gobernador Termico en vivo:** si detecta carga termica sostenida (`CALIENTE`/`SATURADO`), aplica escalones reversibles de CPU boost respetando siempre el snapshot original para el rollback.
- **Preflight RAM Flex Mode:** antes de abrir el juego avisa si la RAM actual amenaza el techo Dual-Channel de 16 GB y muestra los top 3 procesos pesados en fondo como sugerencia opcional (**nunca cierra procesos automaticamente**).
- **Monitor en Vivo + Overhead propio:** actualiza cada 1 segundo consola y `state/live_metrics.json` con Juego detectado, FPS / 1% Low, GPU % + GPU busy ms, CPU % / Freq %, RAM vs 16 GB Dual-Channel, Nivel Termico, Gobernador y el consumo propio de `igpu-forge`.
- **Diagnostico tecnico automatico y subcomando `diagnose`:** genera `telemetry/<session>_diagnosis.json` al terminar y permite analizar cualquier sesion previa (`.jsonl` o `_summary.json`).

## Principios de seguridad
- **Cero inyeccion:** usa **Magpie v0.13.0** (compositor externo por Desktop Duplication / WGC) y **PresentMon v2.6.1** (ETW externo sin hooks).
- **Cero Ring-0 / MSR:** todo control energetico y termico usa exclusivamente `powercfg` oficial de Windows.
- **Cero modificacion de juegos:** nunca toca archivos `.exe`, `.dll`, `.sys` ni partidas guardadas.
- **Reversion en un paso (<2s):** toda sesion crea un snapshot atomico en `state/session_snapshot.json`, lanza un watchdog en PowerShell y revierte los 4 parametros de energia, configuracion y procesos con `igpu-forge.cmd restore`.
- **Cero dependencias pip:** funciona directamente con Python 3.12+ (stdlib puro) y Windows PowerShell 5.1.

## Uso rapido (sin instalar nada globalmente)

```cmd
:: 1. Ver hardware detectado (incl. Flex Mode), energia actual, perfil recomendado y backends
igpu-forge.cmd status

:: 2. Descargar Magpie portable y PresentMon CLI en vendor/ (idempotente)
igpu-forge.cmd bootstrap

:: 3. Iniciar sesion en Modo Frio (default) con monitor en vivo y rollback automatico
igpu-forge.cmd start --process MiJuego.exe

:: 3b. Juegos 3D pesados (AAA / HDRP): Modo Frio + 648p/720p + NIS + 30 FPS cap
igpu-forge.cmd start --thermal cool --preset heavy --process SonsOfTheForest.exe

:: 3c. Otros modos termicos o tope de FPS personalizado
igpu-forge.cmd start --thermal balanced --fps-cap 40
igpu-forge.cmd start --thermal perf --no-live

:: Modo seguro (solo telemetria, sin tocar energia ni lanzar Magpie)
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
1. Ejecuta `igpu-forge.cmd start --thermal cool` (o añade `--preset heavy` para juegos 3D AAA).
2. Revisa el aviso **Preflight RAM Flex Mode** si tienes navegadores o IDEs pesados abiertos.
3. Abre el juego en **modo ventana** a la resolucion indicada (`1152x648`, `1280x720` o `1366x768`).
4. Con la ventana del juego enfocada, presiona **`Alt+Shift+A`** para activar el escalado externo de Magpie.
5. Al presionar `Ctrl+C` o finalizar `--duration`, `igpu-forge` guarda telemetria + diagnostico y revierte automaticamente los 4 controles de energia y Magpie.

## Arquitectura y estructura
- `igpu-forge.cmd`: lanzador raiz Windows.
- `profiles/hardware/`: perfiles `entry-low-vram`, `mid-24gb-flex`, `high-modern-apu` con bloques `thermal_modes` (`cool`, `balanced`, `perf`).
- `profiles/games/`: esquema y recetas seguras (`generic-borderless-768p`, `heavy-3d-cool`).
- `scripts/win/`: automatizacion PowerShell 5.1 (`probe_hw`, `power_ctl`, `window_ctl`, `watchdog_restore`, `bootstrap_tools`).
- `src/igpu_forge/`:
  - `core/`: `models`, `profile_engine`, `transaction`, `config_patcher`, `telemetry_bus`, `thermal_governor`, `feedback_engine`.
  - `adapters/`: `platform/win32`, `upscaler/magpie`, `telemetry/presentmon`, `telemetry/win_perf`.
  - `cli.py`: comandos `status`, `bootstrap`, `start`, `diagnose`, `restore`, `feedback`.
- `tests/`: pruebas unitarias (`python -m unittest discover -s tests -p "test_*.py"`).
