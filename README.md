# igpu-forge

Orquestador externo, modular y 100% reversible para optimizar la experiencia de juego en laptops con graficos integrados (iGPU) en Windows 10/11 64-bit, sin inyectar DLLs ni modificar ejecutables o partidas guardadas.

## Principios de seguridad
- **Cero inyeccion:** usa **Magpie v0.13.0** (compositor externo por Desktop Duplication / WGC) y **PresentMon v2.6.1** (ETW externo sin hooks).
- **Cero modificacion de juegos:** nunca toca archivos `.exe`, `.dll`, `.sys` ni partidas guardadas.
- **Reversion en un paso (<2s):** toda sesion crea un snapshot atomico en `state/session_snapshot.json`, lanza un watchdog en PowerShell y revierte energia, configuracion y procesos con `igpu-forge.cmd restore`.
- **Cero dependencias pip:** funciona directamente con Python 3.12+ (stdlib puro) y Windows PowerShell 5.1.

## Uso rapido (sin instalar nada globalmente)

```cmd
:: 1. Ver hardware detectado (incl. Flex Mode), perfil recomendado y estado
igpu-forge.cmd status

:: 2. Descargar Magpie portable y PresentMon CLI en vendor/ (idempotente)
igpu-forge.cmd bootstrap

:: 3. Iniciar sesion completa (tuning reversible + Magpie + telemetria + rollback automatico)
igpu-forge.cmd start --process MiJuego.exe --duration 300

:: Modo seguro (solo telemetria, sin tocar plan de energia ni lanzar Magpie)
igpu-forge.cmd start --safe --duration 60

:: 4. Reversion manual en un paso (idempotente)
igpu-forge.cmd restore

:: 5. Registrar feedback humano y generar ajuste recomendado para la proxima iteracion
igpu-forge.cmd feedback --text "Se ve un poco borroso en movimiento pero va fluido sin tirones"
```

## Flujo recomendado durante una sesion
1. Ejecuta `igpu-forge.cmd start --process <juego.exe>`.
2. Abre el juego en **modo ventana** a `1280x720`, `1366x768` o `1440x810` segun el perfil activo.
3. Con la ventana del juego enfocada, presiona **`Win+Shift+A`** para activar el escalado de Magpie a pantalla completa.
4. Al presionar `Ctrl+C` o finalizar `--duration`, `igpu-forge` guarda el resumen de telemetria y revierte automaticamente todos los cambios del sistema.

## Estructura
- `igpu-forge.cmd`: lanzador raiz Windows.
- `profiles/hardware/`: perfiles `entry-low-vram`, `mid-24gb-flex`, `high-modern-apu`.
- `profiles/games/`: esquema y recetas seguras de ventana/escalado.
- `scripts/win/`: automatizacion PowerShell 5.1 (`probe_hw`, `power_ctl`, `window_ctl`, `watchdog_restore`, `bootstrap_tools`).
- `src/igpu_forge/`: nucleo transaccional, motor de perfiles, parcheador seguro, adaptadores y CLI.
- `tests/`: pruebas unitarias (`python -m unittest discover -s tests -p "test_*.py"`).
