# GRAVES – Meteor Echo Detector

![Meteor radar web dashboard](/meteor_radar_dashboard.png)

This project is a passive receiving system for detecting meteor echoes from the GRAVES radar signal at **143.050 MHz**. The receiver monitors the spectrum around the signal, looks for short-term increases in signal power, and stores the measured parameters in an SQLite database when an echo ends. The web dashboard then displays statistics, time-series charts, a solar-longitude spectrogram, and event records.

The system is receive-only – **it does not transmit**. It is designed to run on a Raspberry Pi or another Linux computer with a compatible RTL-SDR receiver.

Experimental operation

Meteor Radar Hlohovec is currently in the testing and development phase. The system is continuously being refined, and its detection parameters have changed during testing. The database contains historical records collected under different receiver and detection algorithm configurations. The displayed statistics and detections are therefore preliminary and should not yet be considered validated scientific measurements of meteor activity.

## System overview

The project consists of two main applications:

- **`collector.py`** – runs `rtl_sdr` for continuous raw I/Q acquisition and computes spectrum scans in Python, estimates the noise level, monitors the signal around 143.050 MHz, and detects meteor echoes. When an event ends, it stores its parameters in SQLite.
- `dashboard.py` – provides the web interface through Flask. It incrementally loads new database records, maintains a time-limited in-memory cache, updates statistics and records, and builds the spectrogram.

Both scripts load the shared **`station.toml`** configuration file from the project root. Loading and validation are handled by `station_config.py`. The SQLite database filename is also configured there; the default is `hlohovec.sqlite3`. Its path is resolved relative to the project directory, so it does not depend on the current working directory or on the directory from which a systemd service is launched.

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

![Raspberry Pi 5 and SDR receiver](/rpi5_sdr_meteor_radar.jpeg)

![Three-element Yagi antenna for meteor echo reception](/yagi_meteor_radar.jpeg)

The specific receiver model, antenna, polarization, and pointing direction depend on the receiving station. The important requirement is that the receiver and antenna system reliably cover **143.050 MHz**.

## Requirements

- Raspberry Pi 5 or another Linux computer,
- Raspberry Pi OS or a compatible Debian/Ubuntu distribution,
- Python **3.11 or newer** (recommended; consistent with the library versions listed in `requirements.txt`),
- a USB RTL-SDR-compatible receiver,
- the `rtl_sdr` utility from the `rtl-sdr` package,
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

## Station and collector configuration

All parameters specific to this station are stored in **`station.toml` in the project root**. Both `collector.py` and `dashboard.py` load it through the shared `station_config.py` module. If the file is missing or invalid, the application stops with an explanatory error instead of silently using different values.

The TOML file contains these sections:

| TOML section | Contents |
|---|---|
| `[station]` | station ID, display name, country, WGS84 coordinates |
| `[antenna]` | antenna type, element count, azimuth, elevation, and polarization |
| `[receiver]` | manufacturer, model, serial number, tuner gain and PPM correction |
| `[radar]` | radar name and frequency in Hz |
| `[acquisition]` | tuning centre, sample rate, I/Q block size, capture queue and FFT parameters |
| `[detector]` | SNR threshold, monitored/noise bandwidths, minimum and maximum event duration |
| `[time]` | UTC reference, synchronization service and NTP monitoring interval |
| `[database]` | SQLite database filename |
| `[processing]` | event-filter threshold, spectrogram range and diffusion coefficient used by a model estimate |
| `[dashboard]` | title/subtitle composition, coordinate visibility and backend refresh schedule |
| `[showers]` | enables spectrogram meteor-shower markers and defines their names, IAU codes, and solar-longitude maxima |

The station is currently configured as follows:

| Parameter | Value |
|---|---:|
| Station | Hlohovec (`hlohovec-01`) |
| WGS84 coordinates | `48.429000° N, 17.800000° E` |
| Antenna | 3-element Yagi |
| Azimuth / elevation | `260° / 0°` |
| Antenna polarization | horizontal |
| Receiver | RTL-SDR Blog V4 |
| Radar | GRAVES, `143.050 MHz` |
| Receiver centre frequency | `143.040 MHz` |
| Sample rate | `1.0 MS/s` |
| FFT window | `51200` complex samples (`51.2 ms`) |
| FFT bin spacing | `19.53125 Hz` |
| I/Q block | `102400` bytes |

These are the Hlohovec coordinates previously supplied for this station. For geolocation calculations, they should later be verified at the antenna's exact physical location. The receiving Yagi polarization is confirmed as horizontal. Antenna height above ground and its exact gain/pattern are not guessed in the configuration.

The dashboard builds its title and subtitle from the same `station.toml` file. Changing the station name, antenna, azimuth, elevation, receiver or radar therefore requires no HTML or Python-code edits. Coordinates are stored in the configuration; their display in the subtitle can be enabled with `dashboard.show_coordinates`.

After editing `station.toml`, restart both the `meteor-collector` and `meteor-dashboard` services because the configuration is loaded at process startup. Changes are not applied automatically to already running processes.

### Role of `station_config.py`

`station_config.py` is the shared configuration layer, not a separate service. `load_station_config()` reads the TOML file with Python's standard `tomllib` module, checks required sections and fields, and returns the configuration as a dictionary. It raises `StationConfigError` if the file is missing, TOML parsing fails, a required section or field is missing, a value has the wrong type, or selected values fall outside supported ranges. The applications therefore do not silently substitute unrelated defaults when the station configuration is invalid.

Validation includes, among other checks, latitude/longitude ranges, antenna azimuth/elevation, positive frequencies and bandwidths, a positive even I/Q block size, FFT compatibility with the number of complex samples in a block, queue capacity, minimum/maximum event duration, SNR hysteresis values, spectrogram dimensions, retry settings, refresh-minute values from 0 to 59, and meteor-shower entries (unique code, name, and solar longitude in the range 0–360°). It also verifies that the target and noise-reference bands fit inside the sampled Nyquist interval, that the DC centre is outside the noise-reference band, and that `time.reference = "UTC"` and `fft_hop_samples = fft_size` (the collector currently uses non-overlapping FFT windows).

`build_dashboard_identity()` builds the dashboard title and subtitle from the station name, antenna, pointing, receiver, and radar. These groups can be hidden with `show_antenna_information`, `show_receiver_information`, and `show_radar_information`; coordinates are included only when `show_coordinates = true`.

### Meaning of settings and limits of their use

| Setting | What it controls |
|---|---|
| `[station]` | Station identity and coordinates; coordinates may appear in the subtitle but are not used to calculate solar longitude. |
| `[antenna]` | Antenna description and pointing shown in the subtitle; the application does not electronically control the antenna. |
| `[receiver]` | Tuner gain and PPM correction passed to `rtl_sdr`; manufacturer/model are also used for display. |
| `[radar]` | GRAVES reference frequency used for Doppler calculations and displayed in the subtitle. |
| `[acquisition]` | Receiver tuning, sample rate, synchronous I/Q block size, capture queue capacity, and FFT parameters. |
| `[detector]` | Start and continuation SNR thresholds, consecutive weak-frame limit, target/noise bandwidths, and minimum/maximum event-segment duration. |
| `[time]` | Requested time reference and NTP status polling interval. This setting does not configure Linux's NTP service itself; the service name is used as configuration metadata and stored with event records. |
| `[database]` | SQLite filename; relative paths are resolved from the project root. |
| `[processing]` | Long-event filter, spectrogram years/bins, and diffusion coefficient used in a physical estimate. |
| `[dashboard]` | Dashboard text, visibility of station information, UTC refresh minutes, and retry count/interval. |
| `[showers]` | List of meteor-shower markers shown in the spectrogram. `enabled = false` hides all markers; each item contains `code`, `name`, and `solar_longitude`. |

Not every TOML field is a hardware command. For example, `receiver.serial_number` is empty in the current file and the collector does not use it to select a particular USB receiver. `station.latitude_deg`, `station.longitude_deg`, and `coordinate_reference` are stored station metadata; the dashboard's solar-longitude calculation is geocentric and uses the event's UTC time.

### Meteor-shower markers in the spectrogram

Meteor-shower markers are configured in the `[showers]` section of `station.toml`. The dashboard loads them at startup through `station_config.py`; the list is no longer hard-coded in `dashboard.py`. Each item contains an IAU code, display name, and solar longitude of maximum activity in degrees. Setting `enabled = false` hides all markers without deleting their definitions.

The current list contains 16 reference markers: LYR, ETA, ARI, ZPE, BTA, SDA, CAP, PER, DRA, ORI, STA, NTA, LEO, GEM, URS, and QUA. They provide a visual comparison between detected-echo timing and shower activity periods. **A maximum marker does not mean that an individual echo has been attributed to that shower.** This dashboard feature does not calculate bistatic shower detectability or determine the origin of individual meteors.

Example entry:

```toml
[showers]
enabled = true
items = [
    { code = "PER", name = "Perseids", solar_longitude = 139.7 },
]
```

After changing the list, restart the `meteor-dashboard` service because configuration is loaded when the process starts.

### Current Hlohovec settings

| Parameter | Current value |
|---|---:|
| Tuner gain | `40.2 dB` |
| Frequency correction | `0.0 ppm` (`rtl_sdr` receives a rounded integer value) |
| Receiver centre frequency | `143.040 MHz` |
| GRAVES offset from receiver centre | `+10 kHz` (above the FFT DC centre) |
| Sample rate | `1.0 MS/s` |
| Synchronous I/Q block | `102400 bytes` (`51200` complex samples; `51.2 ms`) |
| Capture queue | `32` blocks (about `1638.4 ms` of I/Q data) |
| FFT window / hop | `51200` complex samples / `51200` samples |
| FFT window duration | `51.2 ms` |
| FFT frequency-bin spacing | `19.53125 Hz` |
| Event start threshold | `14.0 dB SNR` |
| Event continuation threshold | `11.0 dB SNR` |
| Consecutive weak frames tolerated | `1`; the event ends on the second consecutive frame below `11 dB` |
| Target-band width | `5000 Hz` total (`±2500 Hz` around GRAVES) |
| Noise-reference outer limit | `7000 Hz` from GRAVES; reference bins lie outside the target band |
| Minimum stored event-segment duration | `100 ms` |
| Maximum event-segment duration | `50000 ms`; a longer continuous echo is split by the collector |
| Time reference / synchronisation | `UTC` / `systemd-timesyncd` |
| NTP monitor | every `30 s` |
| Database | `hlohovec.sqlite3` (relative to the project root) |
| Long-event filter | peak/scan ratio at least `0.20` for events of `10 s` or longer |
| Spectrogram | `5` solar years × `360` bins |
| Model diffusion coefficient | `2.0 m²/s` |
| Dashboard title | `Meteor Radar Hlohovec` |
| Antenna / receiver / radar information | enabled / enabled / enabled |
| Coordinate display | disabled |
| Dashboard refresh | UTC minutes `1, 16, 31, 46`; `3` attempts, `10 s` apart |

The collector uses `rtl_sdr` for a continuous stream of raw unsigned 8-bit interleaved I/Q samples in synchronous mode (`-S`), reading the stream from standard output. At 1.0 MS/s, each FFT window contains 51,200 complex samples, representing 51.2 ms of data. Each FFT window consists of exactly one 102,400-byte block (51,200 complex samples), so every `rtl_sdr` output block aligns with one FFT window. Each input block represents 51.2 ms of signal. Windows do not overlap. A separate reader thread timestamps I/Q block arrivals before DSP processing; the queue holds 32 blocks, equivalent to about 1,638.4 ms of input. The raw I/Q stream is approximately 2 MB/s before application overhead. If the queue fills, the collector reports an overflow and stops acquisition because processing cannot keep up with incoming data.

For each FFT window, the collector applies a Hann window and computes an FFT. With a 1.0 MS/s sample rate and 51,200 samples, the FFT-bin spacing is 19.53125 Hz, the same as in the previous 2.4 MS/s / 122,880-sample configuration. The 51.2 ms integration interval and the non-overlapping hop are therefore retained while fewer I/Q samples are processed per window. The configured target band is 5,000 Hz wide in total (±2,500 Hz around 143.050 MHz). The noise floor is the median power in the reference bins outside that target band and no farther than 7,000 Hz from the GRAVES frequency. With the receiver centre at 143.040 MHz, GRAVES is 10 kHz above the FFT DC centre; the closest edge of the noise-reference band is 3 kHz above DC. SNR is the difference between the strongest bin in the target band and the estimated noise floor. The dominant Doppler peak is refined using parabolic interpolation between adjacent FFT bins; this interpolation does not change the underlying FFT-bin spacing. The peak count is the number of local maxima in the target band that exceed the configured SNR threshold relative to the estimated noise floor.

### UTC timestamps and timing accuracy

The RTL-SDR does not attach UTC timestamps to individual samples. The collector receives raw I/Q data in synchronous blocks, records a monotonic arrival time for each block, and maps that time to the Raspberry Pi system UTC clock. It separately stores the sample counter so the order and extent of the data can be reconstructed. All stored timestamps are UTC, regardless of the Linux local timezone.

`fft_window_ms` records the 51.2 ms FFT-window duration. Each scan timestamp is estimated from the arrival time of the final synchronous I/Q block in the window, minus half the FFT interval. A separate reader thread records block-arrival time before FFT processing, so DSP processing time does not shift the timestamp. The sample counter is stored separately so the data order and range can be reconstructed. **51.2 ms is both the integration-window duration and the duration represented by one input block; neither value guarantees absolute UTC accuracy.** The RTL-SDR Blog V4 does not provide hardware UTC timestamps for I/Q samples. NTP synchronises the Raspberry Pi system clock, but it does not remove variable USB latency or timestamp individual samples inside the RTL-SDR.

#### Existing NTP time synchronisation on Raspberry Pi 5

The station uses the existing `systemd-timesyncd` service and network time protocol (NTP). A GNSS receiver or physical PPS input is not required for normal collector operation. All stored timestamps use UTC, regardless of the Linux local timezone.

Check synchronisation with:

```bash
timedatectl status
timedatectl timesync-status
```

The first command should report `System clock synchronized: yes` and `NTP service: active`. The second shows the selected NTP server, offset, root distance, delay, and jitter. The collector reads this information outside the DSP thread every 30 seconds and stores the most recent status in `automatic_data` when a meteor event begins:

- `time_sync_status` – `NTP_SYNCED`, `UNSYNCED`, or `UNKNOWN`,
- `time_sync_reference` and `ntp_server` – time reference and server reported by the system,
- `ntp_offset_ns` – reported system-clock offset in nanoseconds,
- `ntp_root_distance_ns`, `ntp_delay_ns`, and `ntp_jitter_ns` – additional NTP metrics,
- `time_sync_service` – system time service (`systemd-timesyncd`).

These fields describe the NTP state at the beginning of an event; they do not measure USB receiver-path latency. `Offset`, `Root distance`, and `Jitter` are live NTP estimates, not a guarantee of absolute timestamp accuracy. For example, an offset below 1 ms does not by itself prove that every captured sample has less than 1 ms UTC error.

A quick station check is also available through `check_ntp_sync.sh`:

```bash
chmod +x check_ntp_sync.sh
./check_ntp_sync.sh
```

The script only reads and reports the system status; it does not change NTP configuration or install services.

**Measurement limitation:** The RTL-SDR Blog V4 does not provide a hardware timestamp attached to each I/Q sample. The collector therefore estimates each FFT-window time from the arrival of I/Q blocks at the host and the Raspberry Pi UTC clock. USB and software latency must be measured and calibrated separately before claiming that two stations have precisely aligned signal-capture times. The 1 ppm TCXO in the RTL-SDR Blog V4 stabilises frequency, not UTC time.

When an event ends, its summary is stored in `automatic_data`; each FFT scan belonging to that event is stored separately in `event_scans`. This table retains each scan's UTC timestamp, sample counter, Doppler shift in Hz, SNR, noise level, and spectral peak count. `peaks_count` in `automatic_data` is the sum of local spectral peaks across the event's scans; it is not the number of meteors or fragments.

#### Lifecycle of a detected event

The collector starts a new event when an FFT scan reaches `detector.threshold_db` or higher (currently 14 dB SNR). Once an event is active, scans at or above `detector.continue_threshold_db` (currently 11 dB) are added to it, even when they are below the 14 dB start threshold. A scan below the continuation threshold is not added to `event_scans`; the first consecutive weak scan is tolerated, while the event is ended and persisted when the configured number of consecutive weak scans is reached (currently two). If the signal recovers to the continuation threshold before that limit, the weak-frame counter is reset and the event continues. A signal in the 11–14 dB range can therefore continue an existing event but cannot start a new one. The event summary and its retained scan rows are written to SQLite in one transaction. An event segment shorter than `minimum_duration_ms` is not stored. On a normal shutdown, the currently active partial segment is also persisted.

`maximum_duration_ms` is enforced by the collector as a maximum duration for one stored event segment. If a continuous echo continues beyond the configured limit (currently 50,000 ms), the collector persists the current segment and starts a new segment with the current qualifying scan. Acquisition itself is not stopped, and continuation data is not intentionally discarded at the split. The dashboard also retains its 50-second exclusion as a defensive filter for records at or above that duration.

For events lasting at least 10 seconds, an additional `peaks_count / lasting_scans` ratio is checked. An event is rejected if it has no peaks or if this ratio is below `processing.non_meteor_low_peak_ratio`. Shorter events do not go through this additional ratio filter. The dashboard processes only records with status `Fall`. The `blocked_events` table also records an explicit exclusion for the known historical record with ID `534`.

New events no longer calculate `LOS_speed` or `radial_wind_ms`. The identically named database columns remain only to preserve historical values. They are left empty for new events.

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

The backend performs its first data load when the dashboard starts, then refreshes its state every 15 minutes in UTC, one minute after each quarter-hour boundary (`00:01`, `00:16`, `00:31`, and `00:46`). These are UTC minutes; local Slovak time differs by a whole-hour offset depending on standard/daylight saving time, not by a change in the minute values. The one-minute grace period lets the collector finish and store an echo that began just before a quarter-hour boundary. After a successful refresh, the backend sends a Server-Sent Events notification (`/api/updates`) to connected dashboards. The browser then makes one `/api/data` request to refresh statistics, charts, records, and the spectrogram together. It does not poll the full data endpoint every 60 seconds. An SSE keep-alive comment is sent after 20 seconds of inactivity; this is not a data refresh. If a refresh fails, the backend retries according to `refresh_retry_count` and `refresh_retry_delay_seconds` (currently three attempts in total, 10 seconds apart). If all attempts fail, no new revision is published and clients retain the last valid snapshot. When a page is first opened, data is loaded immediately; loading is repeated when the tab becomes visible again. The backend recalculates the spectrogram when new valid events arrive, the retention range changes, or on initialisation.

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

When stopped, the collector handles the interrupt signal and terminates the `rtl_sdr` subprocess as well; this is why the unit uses `SIGINT`.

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
GET /api/updates
GET /api/bin?r=<row>&c=<bin>
```

- `/` – the dashboard web interface.
- `/api/data` – statistics, records, chart data, spectrogram data, and the published update revision.
- `/api/updates` – Server-Sent Events notification sent after a successful backend refresh.
- `/api/bin` – details of events in the selected spectrogram bin. The `r` and `c` parameters specify the row and bin indices; invalid values return HTTP `400`. The response includes the Doppler shift, SNR, and peak count.

The spectrogram tooltip displays both the intensity and the actual number of events in a bin. It updates immediately, without animation, to avoid showing the previous bin while the pointer moves. Clicking a bin opens the event details for the selected solar year and solar longitude.

The dashboard uses Flask's built-in development server (`app.run`) on port `5000`. It has no built-in authentication. It is intended for use on a trusted local network; **do not expose port 5000 directly to the public internet**. Public access requires a separately configured production WSGI server, HTTPS, a reverse proxy, and access controls. These components are not included in the current project.

The browser uses JavaScript chart libraries loaded from the jsDelivr CDN, so it must be able to access those resources when loading the dashboard.

## Database and event processing

The SQLite database file configured in `[database].filename` in `station.toml` is located relative to the project directory. Its default name is `hlohovec.sqlite3`. The collector creates and writes to the `automatic_data` table; the dashboard reads measured events and maintains derived record and metadata tables.

The main tables include:

- `automatic_data` – measured events, including UTC date and time, duration, peak and scan counts, Doppler shift, maximum SNR, and NTP synchronisation metadata; the historical `radial_wind_ms` and `LOS_speed` columns are retained but are no longer calculated for new events,
- `event_scans` – individual 51.2 ms FFT scans for each event, including sample counter, UTC timestamp, Doppler shift, SNR, and peak count,
- `top_meteor_records` – the sequence of **Longest Echo** records,
- `strongest_echo_records` – the sequence of **Strongest Echo** records,
- `blocked_events` – events excluded from evaluation, together with the reason,
- `dashboard_metadata` – metadata, including the record-model version.

The collector uses SQLite write-ahead logging (WAL), allowing the dashboard to read the database while the collector writes new events. At startup, the dashboard checks the schema and adds missing columns and derived tables when needed; it does not delete raw events. Record histories are derived tables: they retain successive all-time record-breakers, not every meteor. When the calculation-model version changes (currently `7`), the dashboard rebuilds these histories from available events. Records are evaluated across the database; the time-limited in-memory cache used for statistics and the spectrogram is separate and does not delete database rows.

### Event filtering

The dashboard evaluates events with the `Fall` status. It excludes invalid or suspicious records, including events with zero or negative duration, events lasting **50 seconds or longer**, and certain long events with too few spectral peaks relative to the number of scans. The historical `LOS_speed` and `radial_wind_ms` columns are not used for filtering or new physical calculations.

### Meaning of measured and derived values

- **Duration** – duration of the detected echo.
- **SNR** – maximum signal-to-noise ratio relative to the estimated noise level during the event.
- **Doppler** – frequency shift of the dominant spectral peak relative to 143.050 MHz.
- **`freq_shift_hz`** – estimated dominant-peak Doppler shift in Hz; a separate value is stored for every FFT scan in `event_scans`.
- **`peaks_count`** – sum of local spectral peaks above the detection threshold across all scans in one event. It is not a count of meteors, fragments, or meteor trails.
- **NTP metadata** – synchronisation state, server, and offset/root-distance/delay/jitter estimates captured at the beginning of the event. These do not measure USB I/Q path latency.
- **Legacy `radial_wind_ms` and `LOS_speed`** – historical Doppler-derived values based on a monostatic approximation. They are not independent measurements of atmospheric wind or the meteoroid's total velocity. Existing values are preserved, but new events leave these columns empty and the dashboard does not display them.
- Values for size, mass, and electron line density marked with `~` are model estimates, not direct measurements of a meteoroid.
- `receiver.frequency_correction_ppm` is configurable. When building the `rtl_sdr -p` command, the collector rounds it to a whole ppm; fractional ppm is therefore not passed to the command. A value of `0` does not mean that a particular receiver is perfectly tuned. A 1 ppm error at 143.05 MHz corresponds to approximately 143 Hz; each station's frequency error must be calibrated separately before comparing Doppler measurements across stations.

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


### Tests

If `test_dashboard.py` is present in the checked-out repository, run the dashboard unit tests with:

```bash
cd ~/meteor-collector
.venv/bin/python -m unittest -v test_dashboard
```

The tests cover selected derived-value calculations, suspicious-event filtering, the solar-longitude approximation, and the independent ranking of the two record categories.

## Notes and limitations

- The spectrogram displays the five most recent solar years; the current solar year is shown even when it does not contain any events yet. The dashboard keeps approximately six years of events in memory for its calculation. The cache is trimmed during regular updates according to `MEMORY_RETENTION_DAYS`. The database itself is not deleted or shortened by this limit.
- Solar longitude is calculated with Astropy. Within a process, results are cached by unique UTC date, so the same transformation is not repeated for multiple events on the same day. If the calculation fails, a fallback approximation is used and a warning is written to the log.
- Historical `LOS_speed` and `radial_wind_ms` values are preserved exactly as stored. The dashboard no longer recalculates or backfills these legacy values; raw events are not deleted.
- The collector keeps one long-lived SQLite connection for writing events and commits each completed event separately. WAL allows the dashboard to read concurrently.
- The dashboard has no authentication and uses Flask's built-in server. Do not expose it directly to the internet without additional configuration.
- The SQLite database, virtual environment, and logs are listed in `.gitignore`; keep this in mind when backing up or transferring the project.

## License

The project is licensed under the **GNU Affero General Public License v3.0 or later** (`AGPL-3.0-or-later`). The full license text is available in the `LICENSE` file in the source repository.

You may use, modify, and distribute the code in accordance with the AGPL. If you make a modified version available to users over a network, the license requires you to make the corresponding source code available to those users as well.

## Source code

[GitHub – rajkane/meteor-collector](https://github.com/rajkane/meteor-collector)
