# GRAVES – Meteor Echo Detector

![Meteor radar web dashboard](/images/meteor_radar_dashboard.png)

This project is a passive receiving system for detecting meteor echoes from the GRAVES radar signal at **143.050 MHz**. The receiver monitors the spectrum around the signal, looks for short-term increases in signal power, and stores the measured parameters in an SQLite database when an echo ends. The web dashboard then displays statistics, time-series charts, a solar-longitude spectrogram, and event records.

The system is receive-only – **it does not transmit**. It is designed to run on a Raspberry Pi or another Linux computer with a compatible RTL-SDR receiver.

## System overview

The project consists of two main applications:

- **`collector.py`** – runs the `rtl_power` system utility, processes its spectrum scans, estimates the noise level, monitors the signal around 143.050 MHz, and detects meteor echoes. When an event ends, it stores its parameters in SQLite.
- `dashboard.py` – provides the web interface through Flask. It incrementally loads new database records, maintains a time-limited in-memory cache, updates statistics and records, and builds the spectrogram.

Both scripts use the **`hlohovec.sqlite3`** database. The database is created or updated in the same directory as the source files, so its path does not depend on the current working directory or on the directory from which a systemd service is launched.

The dashboard displays, among other things:

- event counts for the current UTC hour, the current UTC day, and the current UTC month,
- the time and duration of the latest recorded echo,
- hourly and daily event charts,
- a five-year solar-longitude spectrogram,
- the **Longest Echo** record – the longest event that passed the filter,
- the **Strongest Echo** record – the event with the highest score calculated from duration and SNR.

The spectrogram has 360 solar-longitude bins covering 0–359°. The 360° value is only the right-hand edge of the axis. As the pointer moves, the tooltip displays the intensity and event count for the cell directly under the pointer. Hover and click use the same pointer-to-row/bin coordinate mapping, so selection does not depend on which neighbouring cells contain data. Clicking any bin, including an empty one, opens the event table for that solar year and solar longitude; an empty bin displays zero records.

The vertical axis uses **solar years**, not calendar years. A solar year runs from one March vernal equinox to the next. A row labelled, for example, `2026/27`, therefore covers events from the vernal equinox in 2026 up to the following vernal equinox in 2027. Solar longitude progresses from 0° to 360° during this period; crossing 360° begins a new solar year. The most recent solar year is shown at the top.

## Hardware

The basic setup consists of a Raspberry Pi or another computer, an RTL-SDR receiver, and an antenna suitable for receiving the GRAVES signal in the 143 MHz band.

![Raspberry Pi 5 and SDR receiver](/images/rpi5_sdr_meteor_radar.jpeg)

![Three-element Yagi antenna for meteor echo reception](/images/yagi_meteor_radar.jpeg)

The specific receiver model, antenna, polarization, and pointing direction depend on the receiving station. The important requirement is that the receiver and antenna system reliably cover **143.050 MHz**.

## Requirements

- Raspberry Pi 5 or another Linux computer,
- Raspberry Pi OS or a compatible Debian/Ubuntu distribution,
- Python **3.11 or newer** (recommended; consistent with the library versions listed in `requirements.txt`),
- a USB RTL-SDR-compatible receiver,
- the `rtl_power` system utility from the `rtl-sdr` package,
- an antenna and coaxial feed suitable for the received band,
- network connectivity for remote dashboard access; the browser also needs access to the Chart.js libraries loaded from the jsDelivr CDN to render the charts.

## Installation on Raspberry Pi 5

The following instructions assume a Debian-based Raspberry Pi OS installation and a regular user account. The example places the project in `~/meteor-collector`.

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

### 3. Create a virtual environment and install Python packages

```bash
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

The virtual environment keeps the project's libraries separate from the system Python installation. Dependencies are listed in `requirements.txt` and include Flask, APScheduler, NumPy, and Astropy.

### 4. Check the RTL-SDR receiver

Connect the receiver to a USB port and check whether the system detects it:

```bash
rtl_test -t
```

Stop the test with `Ctrl+C`. If an access error occurs, check the udev rules and RTL-SDR permissions/groups for your distribution. If the system utility reports that another driver or process is using the device, resolve that conflict before starting the collector.

## Collector configuration

The main reception and detection parameters are defined as constants near the beginning of `collector.py`:

| Constant | Default value | Description |
| ----------------- | ----------------------: | ------------------------------------------------------ |
| `TUNER_GAIN` | `40.2` | tuner gain in dB |
| `THRESHOLD_DB` | `12.0` | SNR detection threshold above the estimated noise floor |
| `TARGET_FREQ_HZ` | `143050000` | target frequency, 143.050 MHz |
| `SWEEP_RANGE` | `143.025M:143.075M:20` | scan range and 20 Hz frequency step |
| `WINDOW_BW_HZ` | `3000` | monitored bandwidth of 3 kHz around the target frequency |
| `GUARD_BAND_HZ` | `5000` | band used to estimate the noise level |
| `MIN_DURATION_MS` | `100` | minimum duration of an event stored in the database |

The collector runs `rtl_power` with a `0.2 s` interval. Detection starts when the difference between the maximum power in the monitored band and the estimated noise level reaches at least `12 dB`. An event is stored after it ends, and only if it reaches the minimum duration of `100 ms`.

After an event ends, the system stores, among other values, the UTC date and time to millisecond precision, duration, number of processed scans, number of local spectral peaks, Doppler frequency shift, maximum SNR, and Doppler-derived velocity values `radial_wind_ms` and `LOS_speed`. `radial_wind_ms` is stored in m/s to two decimal places, while `LOS_speed` is stored in km/s to three decimal places.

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

You can find the Raspberry Pi IP address with:

```bash
hostname -I
```

The backend loads records at startup and then checks for new records every 15 minutes, at minutes `00`, `15`, `30`, and `45`. The web page refreshes statistics and charts every 60 seconds; it fetches the spectrogram from the API every 15 minutes. The backend rebuilds the spectrogram only when new valid events arrive or when its retention range changes.

## Running as systemd services

For continuous Raspberry Pi operation, it is recommended to run the collector and dashboard as separate systemd services. The following units assume that the project is located in `~/meteor-collector` and that the services run under a regular user account.

In the examples, replace `pi` with the actual Raspberry Pi username. The systemd `%h` specifier represents the home directory of the user specified by `User=`.

### 1. Collector service

Create the service file:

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

When stopped, the collector handles the interrupt signal and terminates the `rtl_power` subprocess as well; this is why the unit uses `SIGINT`.

### 2. Dashboard service

Create the second service file:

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

Replace `pi` here as well with the username under which the project is installed. This account must have read and write permissions for the project directory because both scripts use the same SQLite database.

### 3. Enable the services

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

Logs are written to the systemd journal. The project does not create separate application log files in the `logs/` directory.

## Dashboard and API

The dashboard is implemented with Flask. Available HTTP endpoints:

```text
GET /
GET /api/data
GET /api/bin?r=<row>&c=<bin>
```

- `/` – the dashboard web interface.
- `/api/data` – statistics, records, chart data, and spectrogram data.
- `/api/bin` – details of events in the selected spectrogram bin. The `r` and `c` parameters specify the row and bin indices; invalid values return HTTP `400`. The response includes, among other fields, the Doppler shift, `radial_wind_ms`, `LOS_speed`, SNR, and peak count.

The spectrogram tooltip displays both the intensity and the actual number of events in a bin. It updates immediately, without animation, to avoid showing the previous bin while the pointer moves. Clicking a bin opens the event details for the selected solar year and solar longitude.

The dashboard uses Flask's built-in development server (`app.run`) on port `5000`. It has no built-in authentication. It is intended for use on a trusted local network; **do not expose port 5000 directly to the public internet**. Public access requires a separately configured production WSGI server, HTTPS, a reverse proxy, and access controls. These components are not included in the current project.

The browser uses JavaScript chart libraries loaded from the jsDelivr CDN, so it must be able to access those resources when loading the dashboard.

## Database and event processing

The `hlohovec.sqlite3` database is located next to the scripts. The collector creates and writes to the `automatic_data` table; the dashboard reads measured events and maintains derived record and metadata tables.

The main tables include:

- `automatic_data` – measured events, including UTC date and time, duration, peak and scan counts, Doppler shift, maximum SNR, `radial_wind_ms`, and `LOS_speed`,
- `top_meteor_records` – the sequence of **Longest Echo** records,
- `strongest_echo_records` – the sequence of **Strongest Echo** records,
- `blocked_events` – events excluded from evaluation, together with the reason,
- `dashboard_metadata` – metadata, including the record-model version.

The collector uses SQLite write-ahead logging (WAL), allowing the dashboard to read the database while the collector writes new events.

### Event filtering

The dashboard evaluates events with the `Fall` status. It excludes invalid or suspicious records, including events with zero or negative duration, events lasting **50 seconds or longer**, and certain long events with too few spectral peaks relative to the number of scans. The Doppler-derived `LOS_speed` value is not used as a hard threshold for deciding whether an event is a meteor.

### Meaning of measured and derived values

- **Duration** – duration of the detected echo.
- **SNR** – maximum signal-to-noise ratio relative to the estimated noise level during the event.
- **Doppler** – frequency shift of the dominant spectral peak relative to 143.050 MHz.
- **Radial wind (`radial_wind_ms`)** – the radial velocity component derived from the Doppler frequency shift and stored in m/s. The column name is historical; this is not an independent measurement of atmospheric wind.
- **LOS speed (`LOS_speed`)** – the same Doppler-derived radial velocity component expressed in km/s. It is not a direct measurement of the meteoroid's total velocity or of atmospheric wind.
- Values for size, mass, and electron line density marked with `~` are model estimates, not direct measurements of a meteoroid. Doppler-derived radial velocity values are also displayed with `~` to distinguish them from independent measurements.

The score used for the **Strongest Echo** record is:

\[
S_{event} = T \times 10^{SNR/10}
\]

where `T` is the event duration in seconds. The electron line density estimate uses:

\[
q = \frac{4\pi^2DT}{\lambda^2r_e}
\]

The implementation uses a diffusion coefficient of `D = 2.0 m²/s` and a wavelength derived from the GRAVES frequency. The mass and diameter estimates use the empirical relationships `15 mg/s` and `2.5 × T^(1/3) mm`. These quantities should be interpreted as approximate model estimates.

## Maintenance

### Rebuilding the record history

If the formulas or evaluation rules change, you can rebuild the derived record histories. First stop the dashboard so it does not access the database during the operation:

```bash
sudo systemctl stop meteor-dashboard
cd ~/meteor-collector
.venv/bin/python dashboard.py --rebuild-top-records
sudo systemctl start meteor-dashboard
```

This operation rebuilds the record tables. It does not delete raw events from `automatic_data`.

### Migrating an older database

The `migration_old_data.py` script creates a new database containing only records with the `Fall` status:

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

- The spectrogram displays the five most recent solar years; the current solar year is shown even when it does not contain any events yet. The dashboard keeps approximately six years of events in memory for its calculation. The cache is trimmed during regular updates according to `MEMORY_RETENTION_DAYS`. The database itself is not deleted or shortened by this limit.
- Solar longitude is calculated with Astropy. Within a process, results are cached by unique UTC date, so the same transformation is not repeated for multiple events on the same day. If the calculation fails, a fallback approximation is used and a warning is written to the log.
- Historical migrations for `LOS_speed`, `radial_wind_ms`, and timestamp precision are tracked in `dashboard_metadata` and are run only once for each migration version. Missing historical `radial_wind_ms` values are derived from `freq_shift`; raw events are not deleted.
- The collector keeps one long-lived SQLite connection for writing events and commits each completed event separately. WAL allows the dashboard to read concurrently.
- The dashboard has no authentication and uses Flask's built-in server. Do not expose it directly to the internet without additional configuration.
- The SQLite database, virtual environment, and logs are listed in `.gitignore`; keep this in mind when backing up or transferring the project.

## License

The project is licensed under the **GNU Affero General Public License v3.0 or later** (`AGPL-3.0-or-later`). The full license text is available in the `LICENSE` file in the source repository.

You may use, modify, and distribute the code in accordance with the AGPL. If you make a modified version available to users over a network, the license requires you to make the corresponding source code available to those users as well.

## Source code

[GitHub – rajkane/meteor-collector](https://github.com/rajkane/meteor-collector)
