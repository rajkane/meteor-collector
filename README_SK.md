# GRAVES – detektor meteorických odrazov

![Webový dashboard meteorického radaru](/meteor_radar_dashboard.png)

Projekt je pasívny prijímací systém na detekciu meteorických odrazov radarového signálu GRAVES na frekvencii **143,050 MHz**. Prijímač sleduje spektrum v okolí signálu, vyhľadáva krátkodobé zvýšenia výkonu a po skončení echa uloží namerané parametre do databázy SQLite. Webový dashboard následne zobrazuje štatistiky, časové grafy, spektrogram podľa slnečnej dĺžky a priebežné záznamy.

Systém je iba prijímací – **nič nevysiela**. Je určený na prevádzku na Raspberry Pi alebo inom Linuxovom počítači s kompatibilným RTL-SDR prijímačom.

## Prehľad systému

Projekt tvoria dve hlavné aplikácie:

- **`collector.py`** – spúšťa systémový nástroj `rtl_power`, spracúva jeho spektrálne skeny, odhaduje úroveň šumu, sleduje signál v okolí 143,050 MHz a deteguje meteorické echa. Po skončení udalosti uloží jej parametre do SQLite.
- `dashboard.py` – poskytuje webové rozhranie cez Flask. Načíta nové údaje z databázy inkrementálne, udržiava časovo obmedzenú pamäťovú cache, aktualizuje štatistiky a rekordy a pripravuje spektrogram.

Oba skripty používajú databázu **`hlohovec.sqlite3`**, ktorú vytvárajú alebo aktualizujú v rovnakom adresári, v akom sa nachádzajú zdrojové súbory. Cesta teda nezávisí od aktuálneho pracovného adresára ani od toho, odkiaľ je spustená systemd služba.

Dashboard zobrazuje najmä:

- počet udalostí v aktuálnej UTC hodine, za dnešný UTC deň a aktuálny UTC mesiac,
- čas a trvanie posledného zaznamenaného echa,
- hodinový a denný graf udalostí,
- päťročný spektrogram podľa slnečnej dĺžky,
- rekord **Longest Echo** – najdlhšiu udalosť, ktorá prešla filtrom,
- rekord **Strongest Echo** – udalosť s najvyšším skóre vypočítaným z trvania a SNR.

Spektrogram má 360 binov slnečnej dĺžky v rozsahu 0–359°. Hodnota 360° predstavuje iba pravý okraj osi. Tooltip pri pohybe kurzora zobrazuje intenzitu a počet udalostí v bunke pod kurzorom. Hover aj kliknutie používajú rovnaké mapovanie súradníc kurzora na riadok a bin, takže výber nezávisí od toho, ktoré susedné bunky obsahujú dáta. Kliknutím na ľubovoľný bin vrátane prázdneho sa otvorí tabuľka udalostí pre príslušný solárny rok a slnečnú dĺžku; pri prázdnom bine tabuľka zobrazí nulový počet záznamov.

Vertikálna os používa **solárne roky**, nie kalendárne roky. Jeden solárny rok trvá od okamihu jednej marcovej jarnej rovnodennosti po okamih nasledujúcej jarnej rovnodennosti. Riadok označený napríklad `2026/27` preto zahŕňa udalosti od jarnej rovnodennosti v roku 2026 až po nasledujúcu jarnú rovnodennosť v roku 2027. Slnečná dĺžka sa v tomto období mení od 0° po 360°; po prekročení 360° sa začne nový solárny rok. Najnovší solárny rok je zobrazený v hornom riadku.

## Hardvér

Základná zostava pozostáva z počítača Raspberry Pi, RTL-SDR prijímača a antény vhodnej na príjem signálu GRAVES v pásme 143 MHz.

![Raspberry Pi 5 a SDR prijímač](/rpi5_sdr_meteor_radar.jpeg)

![Trojprvková Yagi anténa pre príjem meteorických odrazov](/yagi_meteor_radar.jpeg)

Konkrétny model prijímača, anténa, jej polarizácia a smerovanie závisia od použitej prijímacej stanice. Dôležité je, aby prijímač a anténna sústava spoľahlivo pokrývali frekvenciu **143,050 MHz**.

## Požiadavky

- Raspberry Pi 5 alebo iný Linuxový počítač,
- Raspberry Pi OS alebo kompatibilná Debian/Ubuntu distribúcia,
- Python **3.11 alebo novší** (odporúčané; zodpovedá verziám knižníc uvedeným v `requirements.txt`),
- RTL-SDR kompatibilný USB prijímač,
- systémový nástroj `rtl_power` z balíka `rtl-sdr`,
- anténa a koaxiálny prívod vhodné pre prijímané pásmo,
- sieťové pripojenie na vzdialený prístup k dashboardu; pre vykreslenie grafov potrebuje prehliadač prístup ku knižniciam Chart.js načítavaným z CDN jsDelivr.

## Inštalácia na Raspberry Pi 5

Nasledujúci postup predpokladá Raspberry Pi OS založený na Debiane a bežný používateľský účet. V príklade sa projekt uloží do adresára `~/meteor-collector`.

### 1. Aktualizácia systému a systémové balíky

```bash
sudo apt update
sudo apt upgrade -y
sudo apt install -y git python3 python3-venv python3-pip rtl-sdr
```

### 2. Stiahnutie projektu

```bash
git clone https://github.com/rajkane/meteor-collector.git
cd meteor-collector
```

### 3. Vytvorenie virtuálneho prostredia a inštalácia Python balíkov

```bash
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

Virtuálne prostredie zabezpečí, že knižnice projektu budú oddelené od systémového Pythonu. Závislosti sú uvedené v `requirements.txt`; patria medzi ne Flask, APScheduler, NumPy a Astropy.

### 4. Kontrola RTL-SDR prijímača

Pripoj prijímač do USB portu a over, či ho systém rozpozná:

```bash
rtl_test -t
```

Test ukonči kombináciou `Ctrl+C`. Ak sa objaví chyba prístupu k zariadeniu, skontroluj pravidlá udev a skupiny oprávnení pre RTL-SDR na svojej distribúcii. Ak systémový nástroj hlási, že zariadenie používa iný ovládač alebo proces, vyrieš tento konflikt pred spustením collectora.

## Konfigurácia collectora

Hlavné parametre príjmu a detekcie sú definované ako konštanty na začiatku súboru `collector.py`:

| Konštanta | Predvolená hodnota | Význam |
| ----------------- | ----------------------: | ------------------------------------------------------ |
| `TUNER_GAIN` | `40.2` | zosilnenie tunera v dB |
| `THRESHOLD_DB` | `12.0` | detekčný prah SNR nad odhadovanou úrovňou šumu |
| `TARGET_FREQ_HZ` | `143050000` | cieľová frekvencia 143,050 MHz |
| `SWEEP_RANGE` | `143.025M:143.075M:20` | rozsah skenovania a frekvenčný krok 20 Hz |
| `WINDOW_BW_HZ` | `3000` | sledované pásmo široké 3 kHz okolo cieľovej frekvencie |
| `GUARD_BAND_HZ` | `5000` | pásmo použité na odhad úrovne šumu |
| `MIN_DURATION_MS` | `100` | minimálne trvanie udalosti uloženej do databázy |

Collector spúšťa `rtl_power` s intervalom `0.2 s`. Detekcia sa začne, keď rozdiel medzi maximom v sledovanom pásme a odhadnutou úrovňou šumu dosiahne aspoň `12 dB`. Udalosť sa uloží až po jej skončení a iba vtedy, ak dosiahne minimálne trvanie `100 ms`.

Po skončení udalosti sa ukladajú najmä dátum a čas UTC s presnosťou na milisekundy, trvanie, počet spracovaných skenov, počet lokálnych spektrálnych peakov, Dopplerov frekvenčný posun, maximálne SNR a Dopplerom odvodené rýchlostné hodnoty `radial_wind_ms` a `LOS_speed`. `radial_wind_ms` je uložené v m/s na dve desatinné miesta a `LOS_speed` v km/s na tri desatinné miesta.

## Manuálne spustenie

Na prvé overenie odporúčam spustiť aplikácie v dvoch samostatných termináloch. Najskôr spusti collector:

```bash
cd ~/meteor-collector
.venv/bin/python collector.py
```

V druhom termináli spusti dashboard:

```bash
cd ~/meteor-collector
.venv/bin/python dashboard.py
```

Dashboard počúva na `0.0.0.0:5000`, takže je dostupný lokálne aj z iných zariadení v rovnakej sieti:

```text
http://localhost:5000
http://IP_ADRESA_RASPBERRY_PI:5000
```

IP adresu Raspberry Pi zistíš napríklad príkazom:

```bash
hostname -I
```

Backend načíta nové záznamy pri štarte a potom ich kontroluje každých 15 minút – v minútach `00`, `15`, `30` a `45`. Webová stránka obnovuje štatistiky a grafy každých 60 sekúnd; spektrogram načíta z API každých 15 minút. Backend spektrogram prepočíta iba po príchode nových platných udalostí alebo po zmene jeho retenčného rozsahu.

## Spustenie ako systemd služby

Na trvalú prevádzku Raspberry Pi je vhodné spúšťať collector a dashboard ako samostatné systemd služby. Nasledujúce jednotky predpokladajú, že projekt je v `~/meteor-collector` a služba beží pod bežným používateľským účtom.

V ukážkach nahraď `pi` skutočným používateľským menom Raspberry Pi. Systémový špecifikátor `%h` v systemd predstavuje domovský adresár používateľa uvedeného v položke `User=`.

### 1. Služba collectora

Vytvor súbor:

```bash
sudo nano /etc/systemd/system/meteor-collector.service
```

Vlož:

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

Collector pri ukončení zachytáva prerušenie a ukončuje aj podproces `rtl_power`; preto má jednotka nastavený signál `SIGINT`.

### 2. Služba dashboardu

Vytvor druhý súbor:

```bash
sudo nano /etc/systemd/system/meteor-dashboard.service
```

Vlož:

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

Aj v tomto súbore nahraď `pi` používateľským menom, pod ktorým je projekt nainštalovaný. Tento účet musí mať právo čítať a zapisovať do adresára projektu, pretože oba skripty používajú spoločnú SQLite databázu.

### 3. Aktivácia služieb

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now meteor-collector.service
sudo systemctl enable --now meteor-dashboard.service
```

Kontrola stavu:

```bash
sudo systemctl status meteor-collector
sudo systemctl status meteor-dashboard
```

Sledovanie logov:

```bash
journalctl -u meteor-collector -f
journalctl -u meteor-dashboard -f
```

Reštart alebo zastavenie:

```bash
sudo systemctl restart meteor-collector
sudo systemctl restart meteor-dashboard
sudo systemctl stop meteor-collector
sudo systemctl stop meteor-dashboard
```

Logy sa zapisujú do systemd journalu. Projekt nevytvára samostatné aplikačné log súbory v adresári `logs/`.

## Dashboard a API

Dashboard je implementovaný pomocou Flask. Dostupné HTTP endpointy:

```text
GET /
GET /api/data
GET /api/bin?r=<riadok>&c=<bin>
```

- `/` – webové rozhranie dashboardu.
- `/api/data` – štatistiky, rekordy, údaje grafov a spektrogram.
- `/api/bin` – podrobnosti udalostí patriacich do vybraného binu spektrogramu. Parametre `r` a `c` označujú index riadka a binu; neplatné hodnoty vracajú HTTP `400`. Odpoveď obsahuje okrem iného Dopplerov posun, `radial_wind_ms`, `LOS_speed`, SNR a počet peakov.

Tooltip spektrogramu zobrazuje intenzitu aj skutočný počet udalostí v bunke. Používa okamžitú aktualizáciu bez animácie, aby pri pohybe myši nezobrazoval predchádzajúcu bunku. Kliknutie používa aktuálnu dátovú sadu grafu a otvorí detail vybraného roku a slnečnej dĺžky.

Dashboard používa Flask vstavaný webový server (`app.run`) na porte `5000`. Nemá vlastnú autentifikáciu. Je určený na použitie v dôveryhodnej lokálnej sieti; **nevystavuj port 5000 priamo do verejného internetu**. Na verejné sprístupnenie je potrebné samostatne nakonfigurovať vhodný produkčný WSGI server, HTTPS, reverznú proxy a prístupové pravidlá. Tieto prvky nie sú súčasťou aktuálneho projektu.

Grafy v prehliadači využívajú JavaScript knižnice načítavané z CDN jsDelivr, preto musí mať klientsky prehliadač pri načítaní dashboardu prístup k týmto zdrojom.

## Databáza a spracovanie udalostí

Databáza `hlohovec.sqlite3` sa nachádza vedľa skriptov. Collector vytvára a zapisuje tabuľku `automatic_data`; dashboard v nej číta namerané udalosti a spravuje odvodené tabuľky rekordov a metadát.

Medzi hlavné tabuľky patria:

- `automatic_data` – namerané udalosti vrátane UTC dátumu a času, trvania, počtu peakov a skenov, Dopplerovho posunu, maximálneho SNR, `radial_wind_ms` a `LOS_speed`,
- `top_meteor_records` – postupnosť rekordov **Longest Echo**,
- `strongest_echo_records` – postupnosť rekordov **Strongest Echo**,
- `blocked_events` – udalosti vylúčené z vyhodnocovania spolu s dôvodom,
- `dashboard_metadata` – metadáta, okrem iného verzia modelu rekordov.

Collector používa SQLite režim WAL, aby dashboard mohol databázu čítať aj počas zápisu nových udalostí.

### Filtrovanie udalostí

Dashboard vyhodnocuje udalosti so stavom `Fall`. Vylučuje neplatné alebo podozrivé záznamy vrátane udalostí s nulovým alebo záporným trvaním, udalostí s trvaním **50 sekúnd a viac** a niektorých dlhých udalostí s nedostatočným počtom spektrálnych peakov vzhľadom na počet skenov. Dopplerom odvodená hodnota `LOS_speed` sa nepoužíva ako pevný limit na rozhodovanie, či ide o meteor.

### Význam meraných a odvodených hodnôt

- **Duration** – trvanie detegovaného echa.
- **SNR** – maximálny pomer signálu k odhadovanej úrovni šumu počas udalosti.
- **Doppler** – frekvenčný posun dominantného spektrálneho peaku voči 143,050 MHz.
- **Radial wind (`radial_wind_ms`)** – radiálna rýchlostná zložka odvodená z Dopplerovho frekvenčného posunu, uložená v m/s. Názov stĺpca je historický; nejde o nezávislé meranie atmosférického vetra.
- **LOS speed (`LOS_speed`)** – tá istá Dopplerom odvodená radiálna rýchlostná zložka vyjadrená v km/s. Nejde o priame meranie celkovej rýchlosti meteoroidu ani o meranie atmosférického vetra.
- Hodnoty veľkosti, hmotnosti a elektrónovej čiarovej hustoty označené `~` sú modelové odhady, nie priame merania meteoroidu. Dopplerom odvodené hodnoty radiálnej rýchlosti sú tiež zobrazované s `~`, aby sa odlíšili od nezávislého merania.

Skóre pre rekord **Strongest Echo** je:

\[
S_{event} = T \times 10^{SNR/10}
\]

kde `T` je trvanie udalosti v sekundách. Odhad elektrónovej čiarovej hustoty používa vzťah:

\[
q = \frac{4\pi^2DT}{\lambda^2r_e}
\]

V implementácii sa používa difúzny koeficient `D = 2.0 m²/s` a vlnová dĺžka odvodená od frekvencie GRAVES. Odhady hmotnosti a priemeru používajú empirické vzťahy `15 mg/s` a `2.5 × T^(1/3) mm`. Tieto veličiny treba interpretovať ako orientačné modelové odhady.

## Údržba

### Prebudovanie histórie rekordov

Ak sa zmenia vzorce alebo pravidlá hodnotenia, môžeš znovu vytvoriť odvodené histórie rekordov. Najskôr zastav dashboard, aby počas operácie nečítal databázu:

```bash
sudo systemctl stop meteor-dashboard
cd ~/meteor-collector
.venv/bin/python dashboard.py --rebuild-top-records
sudo systemctl start meteor-dashboard
```

Operácia obnoví tabuľky rekordov. Nemaže surové udalosti v `automatic_data`.

### Migrácia staršej databázy

Skript `migration_old_data.py` vytvorí novú databázu obsahujúcu iba záznamy so stavom `Fall`:

```bash
cd ~/meteor-collector
.venv/bin/python migration_old_data.py input.sqlite3 hlohovec_clean.sqlite3
```

Ak cieľový súbor už existuje a zámerne ho chceš nahradiť, pridaj `--overwrite`:

```bash
.venv/bin/python migration_old_data.py input.sqlite3 hlohovec_clean.sqlite3 --overwrite
```

### Testy

Jednotkové testy dashboardu spustíš príkazom:

```bash
cd ~/meteor-collector
.venv/bin/python -m unittest -v test_dashboard
```

Testy overujú výpočet vybraných odvodených hodnôt, filtrovanie podozrivých udalostí, aproximáciu slnečnej dĺžky a nezávislé radenie dvoch kategórií rekordov.

## Poznámky a obmedzenia

- Spektrogram zobrazuje päť najnovších solárnych rokov; aktuálny solárny rok sa zobrazuje aj vtedy, keď zatiaľ neobsahuje žiadne udalosti. Dashboard si na jeho výpočet drží v pamäti približne šesť rokov udalostí. Cache sa pri pravidelných aktualizáciách orezáva podľa `MEMORY_RETENTION_DAYS`. Databáza sa týmto limitom nemaže ani neskracuje.
- Slnečná dĺžka sa počíta pomocou Astropy. Výsledok sa v rámci procesu cachuje podľa unikátneho UTC dátumu, preto sa pre viac udalostí z rovnakého dňa nevykonáva rovnaká transformácia opakovane. Pri chybe výpočtu sa použije záložná aproximácia a do logu sa zapíše upozornenie.
- Historické migrácie `LOS_speed`, `radial_wind_ms` a presnosti časových značiek sa evidujú vo `dashboard_metadata` a vykonajú sa iba raz pre danú verziu migrácie. Chýbajúce historické hodnoty `radial_wind_ms` sa dopĺňajú z `freq_shift`; surové udalosti sa nemažú.
- Collector používa jedno dlhodobo otvorené SQLite spojenie na zápis udalostí a potvrdzuje každú dokončenú udalosť samostatným commitom. WAL umožňuje súbežné čítanie dashboardom.
- Dashboard nemá autentifikáciu a používa vstavaný Flask server. Bez ďalšej konfigurácie ho nevystavuj priamo na internet.
- SQLite databáza, virtuálne prostredie a logy sú v `.gitignore`; pri zálohovaní alebo prenose databázy s tým počítaj.

## Licencia

Projekt je licencovaný pod **GNU Affero General Public License v3.0 alebo novšou** (`AGPL-3.0-or-later`). Úplné znenie licencie je v súbore `LICENSE` v zdrojovom repozitári.

Kód môžeš používať, upravovať a šíriť v súlade s podmienkami AGPL. Ak upravenú verziu dashboardu sprístupníš používateľom cez sieť, licencia vyžaduje sprístupniť im aj zodpovedajúci zdrojový kód tejto verzie.

## Zdrojový kód

[GitHub – rajkane/meteor-collector](https://github.com/rajkane/meteor-collector)
