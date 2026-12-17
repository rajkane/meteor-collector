# GRAVES – Meteor Echo Detector

![Meteor radar web dashboard](meteor_radar_dashboard.png)

This project is a passive receiving system for detecting meteor echoes of the GRAVES radar signal at **143.050 MHz**. The receiver monitors the spectrum around the signal, looks for short-lived increases in signal power, and stores the measured parameters of each completed echo in an SQLite database. A web dashboard presents statistics, time-series charts, a solar-longitude spectrogram, and continuously updated records.

The system is receive-only – **it does not transmit**. It is designed to run on a Raspberry Pi or another Linux computer with a compatible RTL-SDR receiver.

## System overview

The project consists of two main applications:

- **`collector.py`** – starts the system `rtl_power` utility, processes its spectrum scans, estimates the noise level, monitors the signal around 143.050 MHz, and detects meteor echoes. When an event ends, its parameters are written to SQLite.
- **`dashboard.py`** – serves the web interface using Flask. It reads the database, updates statistics, and builds the spectrogram and record histories.

Both scripts use the **`hlohovec.sqlite3`** database located in the same directory as the source files. The database path is independent of the current working directory and of the directory from which a systemd service is started.

The dashboard includes:

- event counts for the current hour, day, and month,
- the time and duration of the latest recorded echo,
- hourly and daily event charts,
- a five-year solar-longitude spectrogram,
- the **Longest Echo** record – the longest event that passes the filters,
- the **Strongest Echo** record – the event with the highest score calculated from duration and SNR.

The spectrogram has 360 solar-longitude bins covering 0–359°. The 360° value is only the right edge of the axis. Clicking a bin displays the events assigned to that year and solar-longitude bin.

## Hardware

A basic setup consists of a Raspberry Pi, an RTL-SDR receiver, and an antenna suitable for receiving the GRAVES signal in the 143 MHz band.

![Raspberry Pi 5 and SDR receiver](rpi5_sdr_meteor_radar.jpeg)

![Three-element Yagi antenna for meteor echo reception](yagi_meteor_radar.jpeg)

The exact receiver model, antenna, polarization, and pointing direction depend on the receiving station. The important requirement is that the receiver and antenna system cover **143.050 MHz** reliably.

## Requirements

- Raspberry Pi 5 or another Linux computer,
- Raspberry Pi OS or a compatible Debian/Ubuntu distribution,
- Python **3.11 or newer** (recommended; compatible with the package versions listed in `requirements.txt`),
- an RTL-SDR-compatible USB receiver,
- the `rtl_power` system utility from the `rtl-sdr` package,
- an antenna and coaxial feed suitable for the received band,
- network access for remote dashboard viewing; the browser also needs access to the Chart.js libraries loaded from the jsDelivr CDN to render the charts.

## Installation on Raspberry Pi 5

The following instructions assume Raspberry Pi OS based on Debian and a regular user account. The example installs the project in `~/meteor-collector`.

### 1. Update the system and install system packages

```bash
sudo apt update
sudo apt upgrade -y
sudo apt install -y git python3 python3-venv python3-pip rtl-sdr
```

### 2. Clone the project

```bash
git clone https://github.com/rajkane/meteor-collector.git
cd meteor-collector
```

### 3. Create a virtual environment and install Python dependencies

```bash
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

The virtual environment keeps the project's Python packages separate from the system Python installation. Dependencies are listed in `requirements.txt` and include Flask, APScheduler, NumPy, and Astropy.

### 4. Check the RTL-SDR receiver

Connect the receiver to a USB port and check whether the system can detect it:

```bash
rtl_test -t
```

Stop the test with `Ctrl+C`. If you receive a device-permission error, check the udev rules and RTL-SDR access groups for your distribution. If the system reports that another driver or process is using the device, resolve that conflict before starting the collector.

## Collector configuration

The main reception and detection parameters are defined as constants near the beginning of `collector.py`:

| Constant | Default value | Description |
|---|---:|---|
| `TUNER_GAIN` | `40.2` | tuner gain in dB |
| `THRESHOLD_DB` | `12.0` | SNR detection threshold above the estimated noise level |
| `TARGET_FREQ_HZ` | `143050000` | target frequency, 143.050 MHz |
| `SWEEP_RANGE` | `143.025M:143.075M:20` | sweep range and 20 Hz frequency step |
| `WINDOW_BW_HZ` | `3000` | 3 kHz monitored window around the target frequency |
| `GUARD_BAND_HZ` | `5000` | band used to estimate the noise level |
| `MIN_DURATION_MS` | `100` | minimum event duration stored in the database |

The collector runs `rtl_power` with a `0.2 s` interval. Detection starts when the difference between the maximum power in the monitored window and the estimated noise level reaches at least `12 dB`. An event is stored after it ends and only if it lasts at least `100 ms`.

For each completed event, the collector stores the UTC date and time to millisecond precision, duration, number of processed scans, number of local spectral peaks, Doppler frequency shift, and maximum SNR.

## Running manually

For an initial check, run the applications in two separate terminals. Start the collector first:

```bash
cd ~/meteor-collector
.venv/bin/python collector.py
```

In a second terminal, start the dashboard:

```bash
cd ~/meteor-collector
.venv/bin/python dashboard.py
```

The dashboard listens on `0.0.0.0:5000`, so it is available locally and from other devices on the same network:

```text
http://localhost:5000
http://RASPBERRY_PI_IP_ADDRESS:5000
```

You can find the Raspberry Pi's IP address with:

```bash
hostname -I
```

The backend loads records at startup and then checks for new data every 15 minutes, at minutes `00`, `15`, `30`, and `45`. The web page refreshes statistics and charts every 60 seconds; the spectrogram is refreshed every 15 minutes.

## Running as systemd services

For continuous operation on a Raspberry Pi, run the collector and dashboard as separate systemd services. The following unit files assume that the project is installed in `~/meteor-collector` and that the services run under a regular user account.

Replace `pi` in the examples with the actual Raspberry Pi username. The systemd `%h` specifier represents the home directory of the user specified by `User=`.

### 1. Collector service

Create the unit file:

```bash
sudo nano /etc/systemd/system/meteor-collector.service
```

Add:

```ini
[Unit]
Description=GRAVES Meteor Echo Collector
After=network.target

[Service]
Type=simple
User=pi
WorkingDirectory=%h/meteor-collector
Environment=PYTHONUNBUFFERED=1
ExecStart=%h/meteor-collector/.venv/bin/python %h/meteor-collector/collector.py
Restart=always
RestartSec=5
KillSignal=SIGINT
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
```

On shutdown, the collector handles the interrupt and terminates its `rtl_power` subprocess. This is why the unit uses `SIGINT` as its stop signal.

### 2. Dashboard service

Create the second unit file:

```bash
sudo nano /etc/systemd/system/meteor-dashboard.service
```

Add:

```ini
[Unit]
Description=GRAVES Meteor Radar Dashboard
After=network.target meteor-collector.service

[Service]
Type=simple
User=pi
WorkingDirectory=%h/meteor-collector
Environment=PYTHONUNBUFFERED=1
ExecStart=%h/meteor-collector/.venv/bin/python %h/meteor-collector/dashboard.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Replace `pi` here as well. This account must be able to read and write in the project directory because both scripts use the same SQLite database.

### 3. Enable and start the services

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now meteor-collector.service
sudo systemctl enable --now meteor-dashboard.service
```

Check their status:

```bash
sudo systemctl status meteor-collector
sudo systemctl status meteor-dashboard
```

Follow the logs:

```bash
journalctl -u meteor-collector -f
journalctl -u meteor-dashboard -f
```

Restart or stop the services:

```bash
sudo systemctl restart meteor-collector
sudo systemctl restart meteor-dashboard
sudo systemctl stop meteor-collector
sudo systemctl stop meteor-dashboard
```

Service output is written to the systemd journal. The project does not create separate application log files in a `logs/` directory.

## Dashboard and API

The dashboard is implemented with Flask. Available HTTP endpoints:

```text
GET /
GET /api/data
GET /api/bin?r=<row>&c=<bin>
```

- `/` – the dashboard web interface.
- `/api/data` – statistics, records, chart data, and spectrogram data.
- `/api/bin` – details of events belonging to a selected spectrogram bin. Parameters `r` and `c` specify the row and bin indices; invalid values return HTTP `400`.

The dashboard uses Flask's built-in web server (`app.run`) on port `5000`. It does not provide authentication. It is intended for use on a trusted local network; **do not expose port 5000 directly to the public Internet**. Public deployment requires a separately configured production WSGI server, HTTPS, a reverse proxy, and access controls. These components are not included in the current project.

The browser dashboard loads JavaScript chart libraries from the jsDelivr CDN, so the browser needs network access to those resources when loading the page.

## Database and event processing

The `hlohovec.sqlite3` database is stored next to the scripts. The collector creates and writes the `automatic_data` table; the dashboard reads the measured events and maintains derived record and metadata tables.

The main tables include:

- `automatic_data` – measured events, including UTC date and time, duration, peak and scan counts, Doppler shift, maximum SNR, and a derived LOS value,
- `top_meteor_records` – the **Longest Echo** record history,
- `strongest_echo_records` – the **Strongest Echo** record history,
- `blocked_events` – events excluded from evaluation, together with their reasons,
- `dashboard_metadata` – metadata including the record-model version.

The collector uses SQLite WAL mode so the dashboard can read the database while new events are being written.

### Event filtering

The dashboard evaluates events with status `Fall`. It excludes invalid or suspicious records, including events with zero or negative duration, events lasting **50 seconds or longer**, and some long events with too few spectral peaks relative to the number of scans. The Doppler-derived `LOS_speed` value is not used as a hard cutoff when deciding whether an event is a meteor.

### Measured and derived values

- **Duration** – duration of the detected echo.
- **SNR** – maximum signal-to-noise ratio during the event, relative to the estimated noise level.
- **Doppler** – frequency shift of the dominant spectral peak relative to 143.050 MHz.
- **LOS speed** – a value calculated from the Doppler shift; it is not a direct measurement of meteoroid velocity or atmospheric wind.
- Values for size, mass, and electron line density marked with `~` are model-based estimates, not direct meteoroid measurements.

The score used for the **Strongest Echo** record is:

\[
S_{event} = T \times 10^{SNR/10}
\]

where `T` is the event duration in seconds. The estimated electron line density uses:

\[
q = \frac{4\pi^2DT}{\lambda^2r_e}
\]

The implementation uses a diffusion coefficient of `D = 2.0 m²/s` and a wavelength derived from the GRAVES frequency. Mass and diameter estimates use the empirical relations `15 mg/s` and `2.5 × T^(1/3) mm`. These values should be interpreted as approximate model estimates.

## Maintenance

### Rebuild the record histories

If calculation formulae or ranking rules change, the derived record histories can be rebuilt. Stop the dashboard first so it does not access the database during the operation:

```bash
sudo systemctl stop meteor-dashboard
cd ~/meteor-collector
.venv/bin/python dashboard.py --rebuild-top-records
sudo systemctl start meteor-dashboard
```

This operation rebuilds the record tables. It does not delete the raw events in `automatic_data`.

### Migrate an older database

The `migration_old_data.py` script creates a new database containing only records with status `Fall`:

```bash
cd ~/meteor-collector
.venv/bin/python migration_old_data.py input.sqlite3 hlohovec_clean.sqlite3
```

If the destination file already exists and you intentionally want to replace it, add `--overwrite`:

```bash
.venv/bin/python migration_old_data.py input.sqlite3 hlohovec_clean.sqlite3 --overwrite
```

### Tests

Run the dashboard unit tests with:

```bash
cd ~/meteor-collector
.venv/bin/python -m unittest -v test_dashboard
```

The tests cover selected derived-value calculations, suspicious-event filtering, the solar-longitude approximation, and the independent ranking of the two record categories.

## Notes and limitations

- The spectrogram displays the latest five years with data; the dashboard keeps approximately six years of events in memory for its calculations. This does not delete or shorten the database.
- Solar longitude is calculated with Astropy. If that calculation fails, a fallback approximation is used and a warning is written to the log.
- The dashboard has no authentication and uses Flask's built-in server. Do not expose it directly to the Internet without additional configuration.
- The SQLite database, virtual environment, and logs are ignored by Git; keep this in mind when backing up or transferring the database.

## License

This project is licensed under the **GNU Affero General Public License v3.0 or later** (`AGPL-3.0-or-later`). The full license text is available in the `LICENSE` file in the source repository.

You may use, modify, and distribute the code under the AGPL terms. If you make a modified version of the dashboard available to users over a network, the license requires you to make the corresponding source code for that version available to those users as well.
