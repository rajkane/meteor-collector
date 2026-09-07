# GRAVES Radarový Detektor Meteorov - Hlohovec

Pasívny prijímač meteorických odrazov signálu GRAVES na frekvencii `143.050 MHz`. Stanica v Hlohovci používa RTL-SDR Blog V4 a 3-prvkovú Yagi anténu s azimútom `260°` a eleváciou `0°`. Systém nič nevysiela.

## Prehľad

- `collector.py` spracúva spektrum z `rtl_power`, deteguje echa a ukladá namerané udalosti do SQLite.
- `dashboard.py` poskytuje webový dashboard so štatistikami, grafmi, spektrogramom slnečnej dĺžky a rekordmi.
- `hlohovec.sqlite3` obsahuje namerané udalosti a odvodenú históriu rekordov.

Dashboard zobrazuje počty udalostí za aktuálnu hodinu, deň a mesiac, posledný meteor, hodinový a denný graf, päťročný spektrogram a dva nezávislé rekordy:

- **Longest Echo**: filtrovaná udalosť s najdlhším trvaním.
- **Strongest Echo**: udalosť s najvyšším skóre $S_{event}$ z nameraného SNR a trvania.

Spektrogram používa biny slnečnej dĺžky `0..359°`; značka `360°` je iba pravý okraj osi. Kliknutie na bin zobrazí jeho meteorové udalosti.

## Požiadavky

- Python `3.8+`
- RTL-SDR kompatibilný prijímač
- systémový nástroj `rtl_power` z balíka `rtl-sdr`

```bash
sudo apt install rtl-sdr
pip install -r requirements.txt
```

## Konfigurácia collectora

Hlavné parametre sú v `collector.py`:

| Konštanta | Hodnota | Význam |
|---|---:|---|
| `TUNER_GAIN` | `40.2 dB` | zosilnenie tunera |
| `THRESHOLD_DB` | `12.0 dB` | detekčný prah nad dynamickým šumom |
| `TARGET_FREQ_HZ` | `143050000 Hz` | frekvencia GRAVES |
| `SWEEP_RANGE` | `143.025M:143.075M:20` | rozsah a FFT krok |
| `WINDOW_BW_HZ` | `3000 Hz` | sledované pásmo okolo signálu |
| `GUARD_BAND_HZ` | `5000 Hz` | pásmo pre odhad šumu |
| `MIN_DURATION_MS` | `100 ms` | minimálne trvanie na uloženie |

Collector vždy používa databázu `hlohovec.sqlite3` pri skripte, nezávisle od pracovného adresára systemd služby.

## Spustenie

```bash
python collector.py
python dashboard.py
```

Dashboard je dostupný na `http://localhost:5000` a z lokálnej siete na porte `5000`.

Collector vytvorí udalosť pri SNR aspoň `12 dB`. Po skončení echa uloží dátum, čas s milisekundami, trvanie, počet FFT skenov a peakov, Dopplerov posun a maximálne SNR. SQLite používa WAL režim, aby dashboard mohol čítať počas zápisov.

## Význam hodnôt

`Duration`, `SNR` a `Doppler` sú namerané hodnoty. Prefix `~` označuje odhadnuté hodnoty veľkosti, hmotnosti a elektrónovej čiarovej hustoty:

$$S_{event} = T \times 10^{SNR/10}$$

$$q = \frac{4\pi^2DT}{\lambda^2r_e}$$

Vzťah pre $q$ používa overdense trail model, frekvenciu GRAVES a $D=2.0\ \mathrm{m^2/s}$. Hmotnosť a priemer používajú empirické vzťahy `15 mg/s` a $2.5T^{1/3}$ mm. Nie sú to priame merania meteoroidu.

Dashboard filtruje pravdepodobné artefakty: veľmi dlhé echa a dlhé echa s nízkym počtom peakov, veľkým Dopplerovým driftom alebo nízkym pomerom peakov ku skenom.

## API

```text
GET /api/data
GET /api/bin?r=<riadok>&c=<bin>
```

`/api/data` vracia štatistiky, rekordy v `top_meteors.longest` a `top_meteors.strongest`, dáta grafov a spektrogram. `/api/bin` vracia úplné detaily meteorov z kliknutého binu.

## Databáza

`automatic_data` obsahuje namerané udalosti: `id`, `utc_date`, `utc_time`, `event_status`, `lasting_ms`, `peaks_count`, `lasting_scans`, `freq_shift` a `max_snr`.

`top_meteor_records` uchováva postupnosť rekordov **Longest Echo**. `strongest_echo_records` má rovnaké stĺpce (`source_event_id`, čas, trvanie, SNR, skóre a odvodené hodnoty) pre **Strongest Echo**. `blocked_events` eviduje vylúčené udalosti s dôvodom a časom; `dashboard_metadata` uchováva verziu modelu rekordov.

## Údržba a testy

Po zmene vzorcov alebo pravidiel hodnotenia prebuduj odvodené histórie rekordov:

```bash
sudo systemctl stop meteor-dashboard
cd /home/meteor/Desktop/meteor-collector
.venv/bin/python dashboard.py --rebuild-top-records
sudo systemctl start meteor-dashboard
```

Tým sa nemažú surové udalosti v `automatic_data`, iba odvodené rekordné tabuľky.

```bash
python -m unittest -v test_dashboard
python migration_old_data.py input.sqlite3 hlohovec_clean.sqlite3
```

Pri nahradení existujúcej výstupnej databázy migrácie pridaj `--overwrite`.

Na Raspberry Pi bežia `meteor-collector.service` a `meteor-dashboard.service`:

```bash
sudo systemctl restart meteor-collector
sudo systemctl restart meteor-dashboard
journalctl -u meteor-collector -f
journalctl -u meteor-dashboard -f
```

Logy služieb sú v `journalctl`, nie v priečinku `logs/`.

## Poznámky a limity

- Výpočet slnečnej dĺžky používa Astropy. Pri zlyhaní sa zaloguje warning a použije testovaná aproximácia s odchýlkou pod `0.1°` na reprezentatívnych dátumoch.
- Dashboard drží pre spektrogram v pamäti udalosti približne za posledných šesť rokov; databáza zostáva celá.
- Dashboard nemá autentifikáciu. Nevystavuj port `5000` priamo do verejného internetu bez reverse proxy a prístupových pravidiel.
- SQLite databáza, virtuálne prostredie a logy sú ignorované Gitom.

## Licencia

Tento projekt je licencovaný pod **GNU Affero General Public License v3.0 alebo novšej** (`AGPL-3.0-or-later`). Plné znenie je v súbore [LICENSE](LICENSE).

Môžeš kód používať, upravovať a šíriť podľa podmienok AGPL. Ak upravenú verziu dashboardu sprístupníš používateľom cez sieť, musíš im sprístupniť aj zodpovedajúci zdrojový kód tejto verzie.
