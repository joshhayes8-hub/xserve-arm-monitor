# Xserve ARM Monitor

A lightweight web and native KDE desktop dashboard for monitoring [Automatic Ripping Machine (ARM)](https://github.com/automatic-ripping-machine/automatic-ripping-machine) on Debian-based systems.

**Current source release: 1.2.1**

The web dashboard provides:
- ARM service state and current ripping/transcoding activity.
- A split Active Jobs view: ripping jobs on the left and a scrollable encoding queue on the right, with per-file progress, FPS, ETA and encode counts.
- Process-aware job status detection that identifies stale ARM database entries when the recorded ARM ripper process is no longer running. This is read-only and does not modify ARM's database.
- Whole-pipeline remaining-time estimate, weighted progress bar, active workload counters and separate ripping/encoding timing averages.
- CPU utilisation and processor temperatures for both Xeon packages and their cores.
- Encoding configuration and HandBrake-reported encoder details.
- Responsive layout, consistent heading hierarchy and conditionally colour-coded workload counters.

The pipeline estimate is based on completed title timings, live progress and historical encode durations. The estimator uses ARM's effective track count from its processing log when available, avoiding double-subtraction of skipped titles. It assumes one HandBrake encode at a time and allows ripping to overlap encoding. It is a planning estimate, not a guaranteed completion time; it may show as calibrating when timing history is insufficient.

> **Scope:** This project is a monitoring interface. It reads ARM's database and logs. It does not modify ARM, its ripping workers, MakeMKV, HandBrake, udev rules, or the job scheduler. Stale-status detection only changes the status presented by the monitor. The separate desktop launcher provides service start/stop actions for the dashboard service only.

## Components

- `src/app.py` — Flask API and web server
- `src/templates/index.html` — browser dashboard
- `src/desktop/main.py` — PySide6 desktop application
- `packaging/` — Debian service, launcher, desktop entry, defaults and maintainer scripts

## Requirements

- Debian 13 (amd64) is the current packaging target
- Automatic Ripping Machine installed and configured separately
- ARM service account named `arm`
- Python 3 and Flask for the web backend
- PySide6 Qt Widgets, `kdialog`, and `xdg-utils` for KDE desktop launching
- `pkexec` for the launcher's privileged dashboard-service start/stop actions
- Access for the dashboard service account to the ARM database and log directory

## Configuration

The Debian package uses `/etc/default/xserve-arm-control`:

```sh
ARM_DB_PATH=/home/arm/db/arm.db
ARM_LOG_DIR=/home/arm/logs
ARM_SERVICE_NAME=armui
ARM_CONTROL_HOST=0.0.0.0
ARM_CONTROL_PORT=5000
XARMC_API=http://127.0.0.1:5000
```

Adjust these values for the local ARM installation. The web backend reads the ARM database and logs; it does not write to them. Keep the dashboard port restricted to a trusted network.

## Launcher

The KDE launcher provides exactly five actions: open the web dashboard, open the desktop application, open both applications, stop the background dashboard service, and start the background dashboard service. Starting or stopping the dashboard service uses the system's PolicyKit authentication prompt. Stopping it disconnects both interfaces from live data but does not stop Automatic Ripping Machine or any ripping jobs.

## Development

Run the backend from the `src` directory after installing Flask:

```sh
python3 app.py
```

Run the desktop client in a graphical KDE session after installing PySide6:

```sh
python3 desktop/main.py
```

The desktop client connects to `http://127.0.0.1:5000` by default. Set `XARMC_API` to change the API endpoint.

## Debian packaging

The latest packaged baseline remains version 1.0.4 for Debian 13 amd64. Source release 1.2.1 fixes pipeline encode counting when ARM logs an effective track total after title filtering. Source release 1.2.0 added process-aware job status reporting, the pipeline workload view and dashboard refinements. The repository's package build tree is intentionally not committed. Packaging metadata and scripts are in `packaging/`. Recreate a package by assembling the files under the standard Debian package layout and building with `dpkg-deb --build --root-owner-group`.

## Security and privacy

Do not commit ARM databases, logs, media paths, machine-specific IP addresses, credentials, API tokens, virtual environments, or generated `.deb` files. The repository `.gitignore` excludes common local runtime files.

## License

MIT. See [LICENSE](LICENSE).
