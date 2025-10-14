# Breathalyzer Calibration Utilities

This repository now contains both the original Python implementation (`import sys.py`) and a native C++/Qt port located under `cpp/`.

## Building the C++ Application

```bash
cd cpp
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --config Release
```

The resulting executable (`breathalyzer` on Linux/macOS or `breathalyzer.exe` on Windows) mirrors the Python utility’s interface and device-handling logic. Deploy the single binary together with the Qt runtime libraries that `windeployqt` (or the platform-specific Qt deployment tool) produces so the application remains lightweight but fully self-contained.

### Producing a Windows `.exe`

To obtain a ready-to-run folder on Windows:

1. Install **Qt 6.5+** with the MSVC 64-bit toolchain (the same edition used to build the project) and ensure the directory containing `windeployqt.exe` is on your `PATH`. If you prefer, set the `QT_BIN_DIR`, `Qt6_DIR`, or `QTDIR` environment variables to point at the Qt installation.
2. Open an x64 Native Tools Command Prompt for your chosen MSVC toolset.
3. Run the packaging helper:

   ```bat
   cd cpp
   package_win.bat
   ```

The script configures a Release build, compiles the application, and invokes `windeployqt` so that all of the required Qt DLLs sit beside `breathalyzer.exe`. After it finishes, copy the contents of `cpp\dist` to the target computer and launch `breathalyzer.exe` directly—no installer is required.

### Runtime options

The C++ port accepts the same tuning flags as the Python version:

* `--debug` – enable UI timing toasts and log throughput tracking.
* `--enable-toasts` – surface warning/error logs as transient overlay notifications.
* `--autosave-retention <seconds>` – adjust how long auto-saved captures are kept on disk.
* `--autosave-max-files <count>` – bound the number of retained auto-saved captures.
* `--plot-max-points <count>` – clamp the number of rendered data points in the chart.

Auto-saved captures are written beside the user’s Desktop in `Breathalyzer/AutoSave/` (matching the Python app) with timestamped `.txt` dumps. When the preferred directory cannot be created, the executable falls back to writing directly on the Desktop and logs the adjustment just like the Python tool.
