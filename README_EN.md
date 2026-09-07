# GRAVES Meteor Radar Detector - Hlohovec

A passive receiver for meteor reflections of the GRAVES signal at `143.050 MHz`. The Hlohovec station uses an RTL-SDR Blog V4 and a three-element Yagi antenna at azimuth `260°` and elevation `0°`. The system does not transmit.

## Overview

- `collector.py` processes the spectrum from `rtl_power`, detects echoes, and stores measured events in SQLite.
- `dashboard.py` provides a web dashboard with statistics, charts, a solar-longitude spectrogram, and records.
- `hlohovec.sqlite3` contains measured events and derived record histories.

The dashboard shows current-hour, day, and month event counts, the latest meteor, hourly and daily charts, a five-year spectrogram, and two independent records:

- **Longest Echo**: the filtered event with the greatest duration.
- **Strongest Echo**: the event with the highest $S_{event}$ score from measured SNR and duration.

The spectrogram uses solar-longitude bins `0..359°`; `360°` is only the right edge of the axis. Clicking a bin shows its meteor events.

## Requirements

- Python `3.8+`
- RTL-SDR compatible receiver
- the `rtl_power` system utility from the `rtl-sdr` package

```bash
sudo apt install rtl-sdr
pip install -r requirements.txt
```

## Collector Configuration

The main parameters are in `collector.py`:

| Constant | Value | Meaning |
|---|---:|---|
| `TUNER_GAIN` | `40.2 dB` | tuner gain |
| `THRESHOLD_DB` | `12.0 dB` | detection threshold above dynamic noise |
| `TARGET_FREQ_HZ` | `143050000 Hz` | GRAVES frequency |
| `SWEEP_RANGE` | `143.025M:143.075M:20` | sweep range and FFT step |
| `WINDOW_BW_HZ` | `3000 Hz` | monitored band around the signal |
| `GUARD_BAND_HZ` | `5000 Hz` | band used to estimate noise |
| `MIN_DURATION_MS` | `100 ms` | minimum duration saved to the database |

The collector always uses `hlohovec.sqlite3` next to its script, regardless of the systemd service working directory.

## Running

```bash
python collector.py
python dashboard.py
```

The dashboard is available at `http://localhost:5000` and on port `5000` from the local network.

The collector starts an event when SNR reaches `12 dB`. When an echo ends, it stores the date, millisecond timestamp, duration, FFT scan and peak counts, Doppler shift, and maximum SNR. SQLite uses WAL mode so the dashboard can read while events are written.

## Value Meanings

`Duration`, `SNR`, and `Doppler` are measured values. The `~` prefix marks estimated size, mass, and electron line density:

$$S_{event} = T \times 10^{SNR/10}$$

$$q = \frac{4\pi^2DT}{\lambda^2r_e}$$

The $q$ relation uses the overdense-trail model, GRAVES frequency, and $D=2.0\ \mathrm{m^2/s}$. Mass and diameter use empirical relations of `15 mg/s` and $2.5T^{1/3}$ mm. They are not direct meteoroid measurements.

The dashboard filters likely artifacts: very long echoes and long echoes with few peaks, large Doppler drift, or a low peak-to-scan ratio.

## API

```text
GET /api/data
GET /api/bin?r=<row>&c=<bin>
```

`/api/data` returns statistics, records in `top_meteors.longest` and `top_meteors.strongest`, chart data, and spectrogram data. `/api/bin` returns complete meteor details from a selected spectrogram bin.

## Database

`automatic_data` stores measured events: `id`, `utc_date`, `utc_time`, `event_status`, `lasting_ms`, `peaks_count`, `lasting_scans`, `freq_shift`, and `max_snr`.

`top_meteor_records` stores the **Longest Echo** record sequence. `strongest_echo_records` uses the same columns (`source_event_id`, timestamp, duration, SNR, score, and derived values) for **Strongest Echo**. `blocked_events` records excluded events with their reason and timestamp; `dashboard_metadata` stores the record-model version.

## Maintenance and Testing

After changing calculation formulae or ranking rules, rebuild the derived record histories:

```bash
sudo systemctl stop meteor-dashboard
cd /home/meteor/Desktop/meteor-collector
.venv/bin/python dashboard.py --rebuild-top-records
sudo systemctl start meteor-dashboard
```

This does not delete raw events in `automatic_data`; it only recreates the derived record tables.

```bash
python -m unittest -v test_dashboard
python migration_old_data.py input.sqlite3 hlohovec_clean.sqlite3
```

Add `--overwrite` only when intentionally replacing an existing migration output database.

The Raspberry Pi runs `meteor-collector.service` and `meteor-dashboard.service`:

```bash
sudo systemctl restart meteor-collector
sudo systemctl restart meteor-dashboard
journalctl -u meteor-collector -f
journalctl -u meteor-dashboard -f
```

Service logs are available through `journalctl`, not in `logs/`.

## Notes and Limitations

- Solar longitude uses Astropy. If it fails, the dashboard logs a warning and uses a tested approximation within `0.1°` for representative dates.
- The dashboard keeps approximately the latest six years of events in memory for the spectrogram; the database remains complete.
- The dashboard has no authentication. Do not expose port `5000` directly to the public Internet without a reverse proxy and access controls.
- The SQLite database, virtual environment, and logs are ignored by Git.

## License

This project is licensed under the **GNU Affero General Public License v3.0 or later** (`AGPL-3.0-or-later`). See [LICENSE](LICENSE) for the full text.

You may use, modify, and distribute the code under the AGPL terms. If you make a modified dashboard available to users over a network, you must also offer those users the corresponding source code for that version.
