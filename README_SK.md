# GRAVES – detektor meteorických odrazov

![Webový dashboard meteorického radaru](/meteor_radar_dashboard.png)

Projekt je pasívny prijímací systém na detekciu meteorických odrazov radarového signálu GRAVES na frekvencii **143,050 MHz**. Prijímač sleduje spektrum v okolí signálu, vyhľadáva krátkodobé zvýšenia výkonu a po skončení echa uloží namerané parametre do databázy SQLite. Webový dashboard následne zobrazuje štatistiky, časové grafy, spektrogram podľa slnečnej dĺžky a priebežné záznamy.

Systém je iba prijímací – **nič nevysiela**. Je určený na prevádzku na Raspberry Pi alebo inom Linuxovom počítači s kompatibilným RTL-SDR prijímačom.

Experimentálna prevádzka

Meteor Radar Hlohovec je v súčasnosti v testovacej a vývojovej fáze. Systém sa priebežne optimalizuje a jeho detekčné parametre sa počas testovania menia. Databáza obsahuje historické záznamy získané za rôznych nastavení prijímača a detekčného algoritmu. Zobrazené štatistiky a detekcie sú preto predbežné a nemožno ich zatiaľ považovať za validované vedecké merania meteorickej aktivity.

## Prehľad systému

Projekt tvoria dve hlavné aplikácie:

- **`collector.py`** – spúšťa `rtl_sdr` na kontinuálne získavanie surových I/Q vzoriek a v Pythone z nich počíta spektrálne skeny, odhaduje úroveň šumu, sleduje signál v okolí 143,050 MHz a deteguje meteorické echa. Po skončení udalosti uloží jej parametre do SQLite.
- `dashboard.py` – poskytuje webové rozhranie cez Flask. Načíta nové údaje z databázy inkrementálne, udržiava časovo obmedzenú pamäťovú cache, aktualizuje štatistiky a rekordy a pripravuje spektrogram.

Oba skripty načítavajú spoločný konfiguračný súbor **`station.toml`** z koreňového adresára projektu. Načítanie a validáciu zabezpečuje `station_config.py`. Názov databázového súboru je tiež určený v konfigurácii; predvolene je to `hlohovec.sqlite3`. Cesta sa skladá vzhľadom na adresár projektu, takže nezávisí od aktuálneho pracovného adresára ani od toho, odkiaľ je spustená systemd služba.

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
- nástroj `rtl_sdr` z balíka `rtl-sdr`,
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

## Konfigurácia stanice a collectora

Všetky parametre konkrétnej stanice sú v súbore **`station.toml` v koreňovom adresári projektu**. Súbor načítavajú `collector.py` aj `dashboard.py` cez spoločný modul `station_config.py`. Pri chýbajúcej alebo neplatnej konfigurácii sa aplikácia zastaví s vysvetľujúcou chybou namiesto toho, aby potichu použila iné hodnoty.

Konfigurácia obsahuje tieto sekcie:

| Sekcia TOML | Obsah |
|---|---|
| `[station]` | ID, zobrazovaný názov, krajina, WGS84 súradnice |
| `[antenna]` | typ antény, počet prvkov, azimut, elevácia a polarizácia |
| `[receiver]` | výrobca, model, sériové číslo, zisk tunera a PPM korekcia |
| `[radar]` | názov radaru a frekvencia v Hz |
| `[acquisition]` | stredná frekvencia, vzorkovacia frekvencia, veľkosť I/Q bloku, front a FFT parametre |
| `[detector]` | prah SNR, šírka sledovaného a šumového pásma, minimálne a maximálne trvanie |
| `[time]` | časová referencia UTC, systém synchronizácie a interval kontroly NTP |
| `[database]` | názov SQLite databázy |
| `[processing]` | prah filtrovania, rozsah spektrogramu a difúzny koeficient používaný modelovým odhadom |
| `[dashboard]` | skladanie titulku/podtitulku, viditeľnosť súradníc a plán obnovy backendu |
| `[showers]` | povolenie značiek meteorických rojov a ich názvy, IAU kódy a slnečné dĺžky maxím v spektrograme |

Aktuálne hodnoty stanice sú nastavené nasledovne:

| Parameter | Hodnota |
|---|---:|
| Stanica | Hlohovec (`hlohovec-01`) |
| Súradnice WGS84 | `48.429000° N, 17.800000° E` |
| Anténa | 3-element Yagi |
| Azimut / elevácia | `260° / 0°` |
| Polarizácia antény | horizontálna |
| Prijímač | RTL-SDR Blog V4 |
| Radar | GRAVES, `143.050 MHz` |
| Stredná frekvencia prijímača | `143.040 MHz` |
| Vzorkovacia frekvencia | `1.0 MS/s` |
| FFT okno | `51200` komplexných vzoriek (`51.2 ms`) |
| Frekvenčný krok FFT | `19.53125 Hz` |
| I/Q blok | `102400` bajtov |

Súradnice sú hodnoty Hlohovca, ktoré boli predtým poskytnuté pre túto stanicu. Pre geolokačné výpočty ich treba neskôr potvrdiť meraním presne v mieste antény. Potvrdená polarizácia prijímacej Yagi je horizontálna. Výška antény nad terénom a jej presný zisk/diagram nie sú v konfigurácii odhadované.

Dashboard skladá titulok a podtitulok z rovnakého súboru `station.toml`. Pri zmene názvu stanice, antény, azimutu, elevácie, prijímača alebo radaru preto nie je potrebné upravovať HTML ani Python kód. Súradnice sa ukladajú v konfigurácii; ich zobrazenie v podtitulku možno zapnúť cez `dashboard.show_coordinates`.

Po úprave `station.toml` reštartuj služby `meteor-collector` aj `meteor-dashboard`, pretože konfigurácia sa načítava pri štarte procesu. Zmena konfigurácie za behu sa do už spustených procesov automaticky nepremietne.

### Úloha modulu `station_config.py`

`station_config.py` je spoločná konfiguračná vrstva; nie je to samostatná služba. Funkcia `load_station_config()` načíta TOML cez štandardný modul `tomllib`, skontroluje povinné sekcie a polia a vráti konfiguráciu ako slovník. Pri chýbajúcom súbore, chybe TOML, chýbajúcej sekcii, nesprávnom type alebo niektorých neplatných rozsahoch vyhodí `StationConfigError`. Aplikácie tak nespustia meranie ani dashboard s ticho dosadenými náhradnými hodnotami.

Validácia okrem iného kontroluje rozsahy zemepisnej šírky a dĺžky, azimut a eleváciu antény, kladné frekvencie a šírky pásiem, kladnú a párnu veľkosť I/Q bloku, kompatibilitu veľkosti FFT s počtom komplexných vzoriek v bloku, kapacitu frontu, minimálne a maximálne trvanie, hodnoty SNR hysterézie, rozmery spektrogramu, retry parametre, zoznam minút aktualizácie v rozsahu 0–59 a položky meteorických rojov (jedinečný kód, názov a slnečnú dĺžku v rozsahu 0–360°). Overuje tiež, či cieľové a šumové pásmo ležia v rámci vzorkovaného Nyquistovho intervalu a či stredová DC frekvencia neleží v pásme referenčného šumu. Vyžaduje `time.reference = "UTC"` a `fft_hop_samples = fft_size`, pretože collector používa neprekrývajúce sa FFT okná.

Funkcia `build_dashboard_identity()` skladá titulok a podtitulok z názvu stanice, antény, smerovania, prijímača a radaru. Jednotlivé skupiny informácií možno skryť cez `show_antenna_information`, `show_receiver_information` a `show_radar_information`; súradnice sa pridajú iba pri `show_coordinates = true`.

### Význam parametrov a hranice ich použitia

| Nastavenie | Čo ovplyvňuje |
|---|---|
| `[station]` | Identifikáciu stanice a jej súradnice; súradnice sa môžu zobraziť v podtitulku, ale nepoužívajú sa na výpočet slnečnej dĺžky. |
| `[antenna]` | Textové údaje o anténe a jej nasmerovaní v podtitulku; aplikácia anténu elektronicky neriadi. |
| `[receiver]` | Zisk tunera a PPM korekciu odovzdanú príkazu `rtl_sdr`; výrobca/model slúžia aj na zobrazenie informácií. |
| `[radar]` | Referenčnú frekvenciu GRAVES, voči ktorej sa počíta Dopplerov posun, a text v podtitulku. |
| `[acquisition]` | Ladenie prijímača, vzorkovaciu frekvenciu, veľkosť synchronného I/Q bloku, kapacitu frontu a parametre FFT. |
| `[detector]` | Prah SNR na začatie a pokračovanie udalosti, tolerovaný počet slabých skenov, cieľové/šumové pásma a minimálne/maximálne trvanie segmentu udalosti. |
| `[time]` | Požadovanú časovú referenciu a interval obnovovania údajov NTP. Nastavenie samo nekonfiguruje službu NTP v Linuxe; názov služby sa používa ako konfiguračný údaj a metadátum v záznamoch. |
| `[database]` | Názov SQLite súboru; relatívna cesta sa vyhodnotí vzhľadom na koreň projektu. |
| `[processing]` | Filter dlhých udalostí, počet rokov a binov spektrogramu a difúzny koeficient vo fyzikálnom odhade. |
| `[dashboard]` | Text dashboardu, viditeľnosť stanícových údajov, UTC minúty obnovy a počet/interval opakovaných pokusov. |
| `[showers]` | Zoznam značiek meteorických rojov zobrazovaných v spektrograme. `enabled = false` skryje všetky značky; jednotlivé položky obsahujú `code`, `name` a `solar_longitude`. |

Nie všetky polia v TOML sú príkazmi pre hardvér. Napríklad `receiver.serial_number` je v aktuálnom súbore prázdne a collector ho nepoužíva na výber konkrétneho USB prijímača. `station.latitude_deg`, `station.longitude_deg` a `coordinate_reference` sú uložené metadáta stanice; výpočet slnečnej dĺžky v dashboarde je geocentrický a vychádza z UTC času udalosti.

### Meteorické roje v spektrograme

Značky meteorických rojov sa definujú v sekcii `[showers]` súboru `station.toml`. Dashboard ich načíta pri štarte cez `station_config.py`; zoznam už nie je natvrdo zapísaný v `dashboard.py`. Každá položka obsahuje IAU kód, zobrazovaný názov a slnečnú dĺžku maxima v stupňoch. Nastavenie `enabled = false` vypne všetky značky bez odstránenia ich definícií.

Aktuálny zoznam obsahuje 16 referenčných značiek: LYR, ETA, ARI, ZPE, BTA, SDA, CAP, PER, DRA, ORI, STA, NTA, LEO, GEM, URS a QUA. Slúžia na vizuálne porovnanie času výskytu zachytených ech s obdobiami aktivity rojov. **Značka maxima neznamená, že konkrétne echo bolo priradené danému roju.** Dashboard v tejto časti nevypočítava bistatickú detegovateľnosť rojov ani neurčuje pôvod jednotlivých meteorov.

Príklad jednej položky:

```toml
[showers]
enabled = true
items = [
    { code = "PER", name = "Perseids", solar_longitude = 139.7 },
]
```

Po zmene zoznamu reštartuj službu `meteor-dashboard`, pretože konfigurácia sa načítava pri štarte procesu.

### Aktuálne nastavenie Hlohovca

| Parameter | Aktuálna hodnota |
|---|---:|
| Zisk tunera | `40.2 dB` |
| Frekvenčná korekcia | `0.0 ppm` (príkaz `rtl_sdr` dostáva zaokrúhlenú celočíselnú hodnotu) |
| Stredná frekvencia prijímača | `143.040 MHz` |
| Odstup GRAVES od stredu prijímača | `+10 kHz` (nad stredom FFT/DC) |
| Vzorkovacia frekvencia | `1.0 MS/s` |
| Synchronný I/Q blok | `102400 bajtov` (`51200` komplexných vzoriek; `51.2 ms`) |
| Front zachytávania | `32` blokov (približne `1638.4 ms` I/Q dát) |
| FFT okno / hop | `51200` komplexných vzoriek / `51200` vzoriek |
| Dĺžka FFT okna | `51.2 ms` |
| Frekvenčný krok FFT | `19.53125 Hz` |
| Prah začatia udalosti | `14.0 dB SNR` |
| Prah pokračovania udalosti | `11.0 dB SNR` |
| Tolerované slabé skeny za sebou | `1`; udalosť sa ukončí pri druhom po sebe idúcom skene pod `11 dB` |
| Šírka cieľového pásma | celkovo `5000 Hz` (`±2500 Hz` okolo GRAVES) |
| Vonkajšia hranica pásma odhadu šumu | `7000 Hz` od frekvencie GRAVES; referenčné biny ležia mimo cieľového pásma |
| Minimálne trvanie uloženého segmentu | `100 ms` |
| Maximálne trvanie segmentu | `50000 ms`; dlhšiu súvislú udalosť collector rozdelí |
| Časová referencia / synchronizácia | `UTC` / `systemd-timesyncd` |
| NTP monitor | každých `30 s` |
| Databáza | `hlohovec.sqlite3` (relatívne ku koreňu projektu) |
| Filter dlhých udalostí | pomer peakov/skanov najmenej `0.20` pri udalostiach od `10 s` |
| Spektrogram | `5` solárnych rokov × `360` binov |
| Difúzny koeficient modelu | `2.0 m²/s` |
| Titulok dashboardu | `Meteor Radar Hlohovec` |
| Zobrazenie antény / prijímača / radaru | zapnuté / zapnuté / zapnuté |
| Zobrazenie súradníc | vypnuté |
| Obnova dashboardu | UTC minúty `1, 16, 31, 46`; `3` pokusy, odstup `10 s` |

Collector používa `rtl_sdr` na kontinuálny tok surových prekladaných 8-bitových I/Q vzoriek v synchronnom režime (`-S`) a číta ho cez štandardný výstup. Pri vzorkovacej frekvencii 1,0 MS/s obsahuje FFT okno 51 200 komplexných vzoriek, teda 51,2 ms dát. Každé FFT okno tvorí presne jeden blok s veľkosťou 102 400 bajtov (51 200 komplexných vzoriek), takže každý výstupný blok `rtl_sdr` sa zarovnáva s jedným FFT oknom. Jeden vstupný blok predstavuje 51,2 ms signálu. Okná sa neprekrývajú. Samostatné vlákno označuje príchod I/Q blokov časom ešte pred DSP spracovaním; front má kapacitu 32 blokov, čo zodpovedá približne 1 638,4 ms vstupných dát. Samotný I/Q tok predstavuje približne 2 MB/s bez započítania réžie aplikácie. Ak sa front zaplní, collector zaznamená chybu pretečenia a zastaví akvizíciu, pretože spracovanie nestíha prijímať dáta.

Pre každé FFT okno sa vytvorí Hannovo okno a vypočíta FFT. Pri vzorkovacej frekvencii 1,0 MS/s a 51 200 vzorkách je frekvenčný krok FFT 19,53125 Hz, rovnako ako v predchádzajúcej konfigurácii 2,4 MS/s a 122 880 vzoriek. Zachovávame teda integračný interval 51,2 ms aj neprekrývajúci sa krok, ale spracúvame menej I/Q vzoriek. Cieľové pásmo má celkovú šírku 5 000 Hz (±2 500 Hz okolo 143,050 MHz). Šumová úroveň je medián výkonu v referenčných binoch mimo cieľového pásma a najviac 7 000 Hz od frekvencie GRAVES. Pri stredovej frekvencii prijímača 143,040 MHz leží GRAVES 10 kHz nad stredom FFT (DC); najbližší okraj referenčného šumového pásma je 3 kHz nad DC. SNR je rozdiel medzi najsilnejším binom v cieľovom pásme a odhadnutou úrovňou šumu. Dopplerov posun dominantného maxima sa spresňuje parabolickou interpoláciou medzi susednými FFT binmi; interpolácia nemení základný krok FFT binov. Počet peakov je počet lokálnych maxím v cieľovom pásme, ktoré prekročia konfigurovaný prah SNR voči odhadnutému šumu.

### Časové značky a UTC

RTL-SDR neposkytuje časové značky UTC priamo pri vzorkách. Collector prijíma surový I/Q tok v synchronných blokoch, každému bloku zaznamená monotónny čas príchodu a tento čas mapuje na systémové UTC hodiny Raspberry Pi. Samostatne uchováva aj počítadlo vzoriek, aby bolo možné rekonštruovať poradie a rozsah dát. Všetky uložené časy sú UTC bez ohľadu na lokálne časové pásmo Linuxu.

`fft_window_ms` zaznamenáva dĺžku FFT okna (51,2 ms). Časová značka každého okna sa odhaduje z času príchodu posledného synchronného I/Q bloku, od ktorého sa odpočíta polovica FFT intervalu. Čas príchodu zaznamenáva samostatné vlákno ešte pred výpočtom FFT, aby čas DSP spracovania neposúval časovú značku. Počítadlo vzoriek sa uchováva oddelene na rekonštrukciu rozsahu dát. **51,2 ms je dĺžka integračného okna aj trvanie jedného vstupného bloku. Ani jedna z týchto hodnôt nie je zárukou absolútnej UTC presnosti.** RTL-SDR Blog V4 neposkytuje hardvérové UTC časové značky I/Q vzoriek. NTP synchronizuje systémové hodiny Raspberry Pi, ale neodstráni premenlivé oneskorenie USB ani neoznačí jednotlivé vzorky časom priamo v prijímači.

#### Existujúca synchronizácia NTP na Raspberry Pi 5

Stanica používa systémovú synchronizáciu času cez `systemd-timesyncd` a NTP. GNSS modul ani fyzický PPS vstup nie sú potrebné na bežnú prevádzku collectora. Všetky časové značky sa ukladajú v UTC; lokálne časové pásmo nastavené v Linuxe sa pri ukladaní nepoužíva.

Stav synchronizácie overíš príkazmi:

```bash
timedatectl status
timedatectl timesync-status
```

V prvom výstupe očakávaj `System clock synchronized: yes` a `NTP service: active`. Druhý príkaz zobrazuje použitý NTP server, offset, root distance, delay a jitter. Collector tieto údaje načítava mimo DSP vlákna každých 30 sekúnd a pri začiatku meteorickej udalosti uloží posledný dostupný stav do `automatic_data`:

- `time_sync_status` – `NTP_SYNCED`, `UNSYNCED` alebo `UNKNOWN`,
- `time_sync_reference` a `ntp_server` – časová referencia a server oznámený systémom,
- `ntp_offset_ns` – hlásený offset systémových hodín v nanosekundách,
- `ntp_root_distance_ns`, `ntp_delay_ns`, `ntp_jitter_ns` – ďalšie metriky synchronizácie,
- `time_sync_service` – použitá systémová služba (`systemd-timesyncd`).

Ide o stav NTP v čase začiatku udalosti, nie o meranie oneskorenia USB prijímacej cesty. Hodnoty `Offset`, `Root distance` a `Jitter` sú priebežné odhady NTP, nie záruka absolútnej presnosti časovej značky. Napríklad offset pod 1 ms sám osebe neznamená, že každá zachytená vzorka má UTC chybu pod 1 ms.

Na rýchlu kontrolu stanice možno použiť aj pomocný skript `check_ntp_sync.sh`:

```bash
chmod +x check_ntp_sync.sh
./check_ntp_sync.sh
```

Skript iba číta stav systému; nemení konfiguráciu NTP ani neinštaluje ďalšie služby.

**Dôležité obmedzenie merania:** RTL-SDR Blog V4 neposkytuje hardvérový časový štítok priradený ku konkrétnej I/Q vzorke. Collector preto odhaduje čas FFT okna z príchodu I/Q bloku do hostiteľa a z UTC hodín Raspberry Pi. USB a softvérové oneskorenie treba samostatne zmerať a kalibrovať pred tvrdením, že dve stanice majú presne zosúladené časy zachytenia signálu. 1 ppm TCXO v RTL-SDR Blog V4 stabilizuje frekvenciu, nie UTC čas.

Po skončení udalosti sa uloží záznam do `automatic_data`; jednotlivé FFT skeny udalosti sa ukladajú samostatne do `event_scans`. Táto tabuľka uchováva čas skenu v UTC, počítadlo vzoriek, Dopplerov posun v Hz, SNR, úroveň šumu a počet spektrálnych peakov. `peaks_count` v `automatic_data` je súčet lokálnych spektrálnych vrcholov naprieč skenmi udalosti; neznamená počet meteorov ani fragmentov.

#### Životný cyklus detegovanej udalosti

Collector vytvorí novú udalosť, keď FFT sken dosiahne alebo prekročí `detector.threshold_db` (aktuálne 14 dB SNR). Počas aktívnej udalosti sa do nej pridávajú aj skeny s hodnotou aspoň `detector.continue_threshold_db` (aktuálne 11 dB), hoci nedosahujú počiatočný prah 14 dB. Sken pod prahom pokračovania sa do `event_scans` nepridá; prvý po sebe idúci slabý sken sa toleruje, ale po dosiahnutí nakonfigurovaného počtu po sebe idúcich slabých skenov (aktuálne dva) sa udalosť ukončí a uloží. Ak sa signál pred dosiahnutím tohto limitu vráti aspoň na 11 dB, počítadlo slabých skenov sa vynuluje a udalosť pokračuje. Signál v rozsahu 11–14 dB teda môže pokračovať v už aktívnej udalosti, ale nemôže založiť novú. Súhrn udalosti a zachované riadky skenov sa zapíšu do SQLite v jednej transakcii. Segment kratší než `minimum_duration_ms` sa neuloží. Pri korektnom vypnutí sa uloží aj práve rozpracovaný segment.

`maximum_duration_ms` collector vynucuje ako maximálne trvanie jedného uloženého segmentu udalosti. Ak súvislé echo pokračuje dlhšie než nakonfigurovaný limit (aktuálne 50 000 ms), collector uloží dovtedajší segment a aktuálny vyhovujúci sken použije ako začiatok ďalšieho segmentu. Samotná akvizícia sa nezastaví a pokračovanie signálu sa pri rozdelení zámerne nestráca. Dashboard si zároveň ponecháva hranicu 50 sekúnd ako dodatočný ochranný filter záznamov s trvaním rovnakým alebo väčším než táto hodnota.

Pre udalosti s trvaním aspoň 10 sekúnd sa navyše kontroluje pomer `peaks_count / lasting_scans`. Udalosť sa vyradí, ak nemá žiadny peak alebo ak je tento pomer menší než `processing.non_meteor_low_peak_ratio`. Kratšie udalosti týmto dodatočným pomerovým filtrom neprechádzajú. Dashboard spracúva len záznamy so stavom `Fall`. V tabuľke `blocked_events` je okrem toho evidované explicitné vylúčenie známeho historického záznamu ID `534`.

Nové udalosti už nevypočítavajú `LOS_speed` ani `radial_wind_ms`. Rovnomenné stĺpce zostávajú v databáze iba na zachovanie historických hodnôt. Pri nových udalostiach sú prázdne.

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

Backend vykoná prvé načítanie pri štarte dashboardu a potom aktualizuje stav každých 15 minút v UTC, vždy jednu minútu po hranici štvrťhodiny (`00:01`, `00:16`, `00:31`, `00:46`). Ide o minúty UTC; miestny čas na Slovensku má podľa zimného/letného času posun celej hodiny, nie zmenu minút. Jednominútová rezerva umožní collectoru dokončiť a uložiť aj echo, ktoré sa začalo tesne pred hranicou štvrťhodiny. Po úspešnom dokončení backend odošle notifikáciu cez Server-Sent Events (`/api/updates`). Prehliadač následne jedným volaním `/api/data` obnoví štatistiky, grafy, rekordy aj spektrogram. Nevykonáva periodické 60-sekundové načítavanie dát. SSE keep-alive komentár sa posiela po 20 sekundách nečinnosti; nejde o obnovu dát. Pri chybe backend vykoná ďalšie pokusy podľa `refresh_retry_count` a `refresh_retry_delay_seconds` (aktuálne spolu tri pokusy s odstupom 10 sekúnd). Ak všetky zlyhajú, nová revízia sa nepublikuje a klienti ponechajú posledný platný snapshot. Pri otvorení stránky sa dáta načítajú okamžite a po návrate na viditeľnú kartu sa načítanie zopakuje. Backend prepočíta spektrogram pri nových platných udalostiach, zmene retenčného rozsahu alebo pri prvotnej inicializácii.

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

Collector pri ukončení zachytáva prerušenie a ukončuje aj podproces `rtl_sdr`; preto má jednotka nastavený signál `SIGINT`.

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
GET /api/updates
GET /api/bin?r=<riadok>&c=<bin>
```

- `/` – webové rozhranie dashboardu.
- `/api/data` – štatistiky, rekordy, údaje grafov, spektrogram a číslo verzie aktualizácie.
- `/api/updates` – Server-Sent Events notifikácia odoslaná po úspešnom dokončení backendovej aktualizácie.
- `/api/bin` – podrobnosti udalostí patriacich do vybraného binu spektrogramu. Parametre `r` a `c` označujú index riadka a binu; neplatné hodnoty vracajú HTTP `400`. Odpoveď obsahuje Dopplerov posun, SNR a počet peakov.

Dashboard obsahuje štyri súhrnné karty: počet udalostí v aktuálnej UTC hodine, dnes, v aktuálnom UTC mesiaci a posledné echo. Ďalej zobrazuje rekordné karty **Longest Echo** a **Strongest Echo**, hodinový graf za aktuálny UTC deň a denný graf za aktuálny UTC mesiac. Rozloženie je responzívne a rozhranie obsahuje ovládanie celej obrazovky; pri vložení do iframe musí nadradená stránka povoliť fullscreen, inak sa použije rozšírené zobrazenie v rámci stránky.

Spektrogram zobrazuje päť najnovších solárnych rokov a 360 binov slnečnej dĺžky. Intenzita je normalizovaná odmocninou počtu udalostí na rozsah 0–100; samostatná matica zachováva skutočné počty. Zvislé značky a legenda označujú polohy vybraných severných meteorických rojov. Tooltip zobrazuje intenzitu aj skutočný počet udalostí v bunke. Používa okamžitú aktualizáciu bez animácie, aby pri pohybe myši nezobrazoval predchádzajúcu bunku. Kliknutie na ľubovoľný bin vrátane prázdneho otvorí detail vybraného solárneho roka a slnečnej dĺžky; pri prázdnom bine sa zobrazí nulový počet záznamov. Výpočet slnečnej dĺžky používa Astropy a geocentrickú pravú ekliptikálnu sústavu; pri chybe Astropy sa použije približná záložná metóda a zapíše sa upozornenie do logu.

Dashboard používa Flask vstavaný webový server (`app.run`) na porte `5000`. Nemá vlastnú autentifikáciu. Je určený na použitie v dôveryhodnej lokálnej sieti; **nevystavuj port 5000 priamo do verejného internetu**. Na verejné sprístupnenie je potrebné samostatne nakonfigurovať vhodný produkčný WSGI server, HTTPS, reverznú proxy a prístupové pravidlá. Tieto prvky nie sú súčasťou aktuálneho projektu.

Grafy v prehliadači využívajú JavaScript knižnice načítavané z CDN jsDelivr, preto musí mať klientsky prehliadač pri načítaní dashboardu prístup k týmto zdrojom.

## Databáza a spracovanie udalostí

SQLite databáza určená v položke `[database].filename` v súbore `station.toml` sa nachádza vzhľadom na koreňový adresár projektu. Predvolený názov je `hlohovec.sqlite3`. Collector vytvára a zapisuje tabuľku `automatic_data`; dashboard v nej číta namerané udalosti a spravuje odvodené tabuľky rekordov a metadát.

Medzi hlavné tabuľky patria:

- `automatic_data` – namerané udalosti vrátane UTC dátumu a času, trvania, počtu peakov a skenov, Dopplerovho posunu, maximálneho SNR a metadát synchronizácie NTP; historické stĺpce `radial_wind_ms` a `LOS_speed` zostávajú zachované, ale nové hodnoty sa do nich nevypočítavajú,
- `event_scans` – jednotlivé 51,2 ms FFT skeny udalosti s počítadlom vzoriek, UTC časovou značkou, Dopplerovým posunom, SNR a počtom peakov,
- `top_meteor_records` – postupnosť rekordov **Longest Echo**,
- `strongest_echo_records` – postupnosť rekordov **Strongest Echo**,
- `blocked_events` – udalosti vylúčené z vyhodnocovania spolu s dôvodom,
- `dashboard_metadata` – metadáta, okrem iného verzia modelu rekordov.

Collector používa SQLite režim WAL, aby dashboard mohol databázu čítať aj počas zápisu nových udalostí. Pri štarte dashboard kontroluje schému a podľa potreby doplní chýbajúce stĺpce a odvodené tabuľky; surové udalosti nemaže. Histórie rekordov sú odvodené tabuľky: uchovávajú postupné prekonania doterajšieho rekordu, nie každý meteor. Pri zmene verzie výpočtového modelu (aktuálne `7`) dashboard histórie rekordov automaticky prebuduje z dostupných udalostí. Rekordy sa vyhodnocujú naprieč databázou; časovo obmedzená pamäťová cache pre štatistiky a spektrogram je samostatná a databázu nemaže.

### Filtrovanie udalostí

Dashboard vyhodnocuje udalosti so stavom `Fall`. Vylučuje neplatné alebo podozrivé záznamy vrátane udalostí s nulovým alebo záporným trvaním, udalostí s trvaním **50 sekúnd a viac** a niektorých dlhých udalostí s nedostatočným počtom spektrálnych peakov vzhľadom na počet skenov. Historické stĺpce `LOS_speed` a `radial_wind_ms` sa nepoužívajú na filtrovanie ani na nové fyzikálne výpočty.

### Význam meraných a odvodených hodnôt

- **Duration** – trvanie detegovaného echa.
- **SNR** – maximálny pomer signálu k odhadovanej úrovni šumu počas udalosti.
- **Doppler** – frekvenčný posun dominantného spektrálneho peaku voči 143,050 MHz.
- **`freq_shift_hz`** – odhad Dopplerovho posunu dominantného spektrálneho vrcholu v Hz; pre každé FFT okno sa uchováva aj samostatný záznam v `event_scans`.
- **`peaks_count`** – súčet lokálnych spektrálnych vrcholov nad detekčným prahom naprieč všetkými skenmi jednej udalosti. Nie je to počet meteorov, fragmentov ani meteorických stôp.
- **Metadáta NTP** – stav synchronizácie, server a odhady offsetu, root distance, delay a jitter zachytené pri začiatku udalosti. Nevyjadrujú oneskorenie I/Q toku cez USB.
- **Historické `radial_wind_ms` a `LOS_speed`** – staré odvodené hodnoty založené na monostatickom priblížení. Nie sú nezávislým meraním atmosférického vetra ani celkovej rýchlosti meteoroidu. Existujúce hodnoty zostávajú zachované, ale nové udalosti tieto stĺpce nevyplňujú a dashboard ich nezobrazuje.
- Hodnoty veľkosti, hmotnosti a elektrónovej čiarovej hustoty označené `~` sú modelové odhady, nie priame merania meteoroidu.
- `receiver.frequency_correction_ppm` je konfigurovateľná korekcia. Collector ju pri zostavení príkazu `rtl_sdr -p` zaokrúhli na celé ppm; desatinná časť sa preto do príkazu neprenesie. Hodnota `0` neznamená, že je konkrétny prijímač dokonale naladený. Chyba 1 ppm pri 143,05 MHz zodpovedá približne 143 Hz; pred porovnávaním Dopplerových meraní medzi stanicami treba frekvenčnú chybu každej stanice samostatne kalibrovať.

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


### Testy

Ak je v pracovnej kópii repozitára prítomný modul `test_dashboard.py`, jednotkové testy dashboardu spustíš príkazom:

```bash
cd ~/meteor-collector
.venv/bin/python -m unittest -v test_dashboard
```

Testy overujú výpočet vybraných odvodených hodnôt, filtrovanie podozrivých udalostí, aproximáciu slnečnej dĺžky a nezávislé radenie dvoch kategórií rekordov.

## Poznámky a obmedzenia

- Spektrogram zobrazuje päť najnovších solárnych rokov; aktuálny solárny rok sa zobrazuje aj vtedy, keď zatiaľ neobsahuje žiadne udalosti. Dashboard si na jeho výpočet drží v pamäti približne šesť rokov udalostí. Cache sa pri pravidelných aktualizáciách orezáva podľa `MEMORY_RETENTION_DAYS`. Databáza sa týmto limitom nemaže ani neskracuje.
- Slnečná dĺžka sa počíta pomocou Astropy. Výsledok sa v rámci procesu cachuje podľa unikátneho UTC dátumu, preto sa pre viac udalostí z rovnakého dňa nevykonáva rovnaká transformácia opakovane. Pri chybe výpočtu sa použije záložná aproximácia a do logu sa zapíše upozornenie.
- Historické hodnoty `LOS_speed` a `radial_wind_ms` zostávajú v databáze nezmenené. Dashboard ich už neprepočítava ani spätne nedopĺňa; surové udalosti sa nemažú.
- Collector používa jedno dlhodobo otvorené SQLite spojenie na zápis udalostí a potvrdzuje každú dokončenú udalosť samostatným commitom. WAL umožňuje súbežné čítanie dashboardom.
- Dashboard nemá autentifikáciu a používa vstavaný Flask server. Bez ďalšej konfigurácie ho nevystavuj priamo na internet.
- SQLite databáza, virtuálne prostredie a logy sú v `.gitignore`; pri zálohovaní alebo prenose databázy s tým počítaj.

## Licencia

Projekt je licencovaný pod **GNU Affero General Public License v3.0 alebo novšou** (`AGPL-3.0-or-later`). Úplné znenie licencie je v súbore `LICENSE` v zdrojovom repozitári.

Kód môžeš používať, upravovať a šíriť v súlade s podmienkami AGPL. Ak upravenú verziu dashboardu sprístupníš používateľom cez sieť, licencia vyžaduje sprístupniť im aj zodpovedajúci zdrojový kód tejto verzie.

## Zdrojový kód

[GitHub – rajkane/meteor-collector](https://github.com/rajkane/meteor-collector)
