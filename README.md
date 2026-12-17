# Dog Bark Detector

A small always-on box (Raspberry Pi + microphone) that listens to the neighbourhood and
keeps a log of **every time the dogs bark**: date and time, how long, how many barks,
**how loud** (in dB(A), like a sound level meter) and **which dog** it was.

```
$ bark query "SELECT start_time, duration_s, barks, peak_dba, dog_name, night FROM episodes"
start_time           duration_s  barks  peak_dba  dog_name                 night
-------------------  ----------  -----  --------  -----------------------  -----
2026-12-13 22:01:37  3.5         7      71.8      Rex (left neighbour)     1
2026-12-13 22:02:29  1.9         7      68.2      Bella (right neighbour)  1
```

The log is a **SQLite database** (`data/barks.db`), so you can ask it questions in SQL
("how many barks after 22:00 this week, per dog?"). You can also export it to a CSV file
for Excel. A short audio clip of each episode is kept, so you can listen back and so you
have something to show if needed.

A **web dashboard** (open it on your phone or laptop) shows what the microphone hears
in real time, the full log with playable clips, and reports with charts per dog, per
day and per hour. You can label clips and train the dog model from it too.

---

## Contents

1. [How it works](#1-how-it-works)
2. [Shopping list](#2-shopping-list)
3. [One microphone or two?](#3-one-microphone-or-two)
4. [Where to put the microphone(s)](#4-where-to-put-the-microphones)
5. [Set up the Raspberry Pi](#5-set-up-the-raspberry-pi)
6. [Install the software](#6-install-the-software)
7. [Configure the microphone](#7-configure-the-microphone)
8. [Calibrate the loudness (dB)](#8-calibrate-the-loudness-db)
9. [Test it](#9-test-it)
10. [Run it permanently](#10-run-it-permanently)
11. [Teach it which dog is which](#11-teach-it-which-dog-is-which)
12. [The web dashboard](#12-the-web-dashboard)
    · [Read the log and reports](#read-the-log-and-reports-in-the-terminal)
13. [Tuning](#13-tuning)
14. [Maintenance](#14-maintenance)
15. [Troubleshooting](#15-troubleshooting)
16. [Privacy, legal and using the log](#16-privacy-legal-and-using-the-log)
17. [Running on a Mac](#17-running-on-a-mac)
18. [Project layout](#18-project-layout)

---

## 1. How it works

```
 microphone(s) ──► Raspberry Pi
                    │
                    ├─ every 0.5 s: take the last second of sound
                    │     ├─ measure loudness, dB(A)
                    │     └─ if loud enough: YAMNet AI sound classifier → "is this a dog?"
                    │
                    ├─ barks less than 4 s apart are grouped into one "episode"
                    │
                    └─ when an episode ends:
                          ├─ count the individual barks, peak and average dB(A)
                          ├─ fingerprint the voice (pitch, timbre, rhythm, direction)
                          │     → which dog? (learned from examples you label)
                          ├─ save a WAV clip
                          └─ add one row to the database data/barks.db
```

* **Detection** uses [YAMNet](https://github.com/tensorflow/models/tree/master/research/audioset/yamnet),
  a free sound classifier from Google trained on 2 million YouTube clips, which knows
  521 sounds including *Dog*, *Bark*, *Bow-wow*, *Yip* and *Howl*. It runs fully on the
  Pi; nothing is sent to the internet.
* **Loudness** is measured A-weighted (dB(A)), the scale used by noise bylaws and sound
  level meters. You calibrate it once against a meter (a phone app is OK).
* **Which dog** is learned: for the first days every episode is logged as `unknown`.
  You listen to some clips and say "dog A" / "dog B" (a simple keyboard menu), then
  train. From then on each episode is identified automatically, and the old log
  entries are updated too.

## 2. Shopping list

| Item | Recommended | Approx. price (USD) |
|---|---|---|
| Computer | **Raspberry Pi 4 Model B (2 GB or more)** or **Raspberry Pi 5**. A Pi 3B+ works. A Pi Zero 2 W works for one microphone but is slow to set up. | 45–60 |
| Power supply | Official Raspberry Pi USB-C supply (Pi 4: 15 W, Pi 5: 27 W). Cheap supplies cause random crashes. | 8–12 |
| Storage | microSD card **32 GB**, "A1" or "A2" rated (SanDisk, Samsung). For years of 24/7 use a USB SSD is more reliable. | 8–12 |
| Case | Any case with ventilation (or the official case + fan for a Pi 5). | 5–10 |
| Microphone | See next section. | 15–150 |
| Optional | Foam/fur windscreen if the mic is outdoors; weatherproof box (IP65) for outdoor installs; USB extension cable (to put the mic at a window while the Pi stays inside). | 5–25 |
| For calibration | A sound level meter (a basic one is ~$20) **or** a phone app (e.g. NIOSH SLM on iPhone, which is decent). | 0–25 |

You also need, just for the setup, a computer with an SD card reader and your Wi‑Fi
password (or an Ethernet cable).

## 3. One microphone or two?

**Option A – one microphone (simplest, ~$15–40).**
Any USB microphone that works on Linux ("plug and play / UAC class compliant"):
an omnidirectional USB lavalier or conference microphone, or a USB sound card with an
electret microphone. The dogs are told apart only by their voice (pitch, timbre,
rhythm). That works well when the dogs sound different (e.g. a big and a small dog).

**Option B – two microphones = stereo (recommended for telling two dogs apart, ~$60–150).**
Each microphone points towards one neighbour, so the dog on the left is louder on the
left mic and arrives there first. Combined with the voice, this makes identification
very reliable even for dogs that sound alike. Choose one of:

* a **USB audio interface with two mic inputs** (e.g. Behringer UMC202HD, Focusrite
  Scarlett 2i2) + two microphones (any dynamic or condenser mics; omni or cardioid);
* a **portable stereo recorder that works as a USB microphone** (e.g. Zoom H1n/H2n/H4n
  in "audio interface" mode);
* a **stereo USB microphone**. With mics a few cm apart direction works, but spacing
  them 0.5–2 m apart (two mics on cables) works much better.

Whatever you buy, it must show up in `arecord -l` on the Pi (USB "class compliant"
devices all do). Start with Option A if unsure: you can switch later by changing one
line in the config.

## 4. Where to put the microphone(s)

* **Indoors at a window facing the dogs** is the easiest and keeps the hardware dry.
  A slightly open window helps a lot; a closed double-glazed window removes much of the
  sound (you then log what you hear inside, which is also meaningful).
* **Outdoors** (under an eave, on a balcony): use a windscreen and a weatherproof
  box, keep the Pi inside and run a USB extension or the mic cable through.
* Keep it away from fridges, fans, heat pumps, road-facing sides and your own TV.
* With two mics: one pointing to each neighbour, as far apart as practical.
* Note the distance to each neighbour's yard. The dB values are measured **where your
  mic is**, which is what matters for "how loud is it at my house".

## 5. Set up the Raspberry Pi

1. On your computer install **Raspberry Pi Imager** from <https://www.raspberrypi.com/software/>.
2. Insert the SD card, open Imager and choose:
   * Device: your Pi model
   * OS: **Raspberry Pi OS Lite (64-bit)** (under "Raspberry Pi OS (other)"). The desktop
     version also works.
   * Storage: your SD card
3. Click **Edit settings** (or the gear) and set:
   * hostname: `barkpi`
   * username / password (e.g. user `pi`), **remember them**
   * your Wi‑Fi name and password, and your country
   * time zone (important: the log uses local time)
   * Services tab: **Enable SSH** (password authentication)
4. Write the card, put it in the Pi, plug in the microphone and the power supply.
5. Wait 2 minutes, then from your computer's terminal:

   ```bash
   ssh pi@barkpi.local
   ```

   (Windows: use the built-in `ssh` in PowerShell, or PuTTY.) If `barkpi.local` isn't
   found, look up the Pi's IP address in your router's admin page and use that.
6. Update the system:

   ```bash
   sudo apt update && sudo apt full-upgrade -y && sudo reboot
   ```

## 6. Install the software

Copy this project folder to the Pi. From your computer, in the folder that contains
`dog-barking-detector`:

```bash
scp -r dog-barking-detector pi@barkpi.local:~/
```

(Or put the project on GitHub and `git clone` it on the Pi.)

Then on the Pi:

```bash
cd ~/dog-barking-detector
./install.sh
```

This installs the system libraries, a Python virtual environment with the dependencies
(`numpy`, `sounddevice`, `PyYAML`, `ai-edge-litert`), downloads the YAMNet model (4 MB)
into `models/`, creates `config.yaml` from `config.example.yaml`, and installs (but does
not start yet) the `barkdetector` system service. It ends with `YAMNet OK`.

Log out and back in once (`exit`, then `ssh` again) so your user joins the `audio` group.

To save typing, all commands below assume:

```bash
cd ~/dog-barking-detector
alias bark='.venv/bin/python -m barkdetector'
```

(Add the alias line to `~/.bashrc` to keep it.)

## 7. Configure the microphone

1. Check the Pi sees the microphone and find its name:

   ```bash
   arecord -l
   bark devices
   ```

   Look for your USB device in the list (e.g. `USB PnP Sound Device` or `UMC202HD`).
2. Make a 5-second test recording and listen to it on your computer:

   ```bash
   arecord -D plughw:1,0 -f S16_LE -r 48000 -c 1 -d 5 test.wav    # card 1 from arecord -l
   ```

   ```bash
   scp pi@barkpi.local:~/dog-barking-detector/test.wav .            # run on your computer
   ```

3. Set the microphone gain with `alsamixer` (press **F6** to choose the USB card,
   **F4** for capture controls, arrows to adjust, **Esc** to quit). Aim for loud barks
   that don't clip; the `calibrate` command below warns about clipping. Save with
   `sudo alsactl store`. Audio interfaces with a physical gain knob: use the knob.
4. Edit the config:

   ```bash
   nano config.yaml
   ```

   * `audio.device`: part of the device name, e.g. `"USB"` or `"UMC202HD"` (or its index).
   * `audio.channels`: `1` for one mic, `2` for stereo / two mics.
   * `audio.samplerate`: keep `48000` (use `16000` if your device refuses 48000).
   * `dogs`: give each dog a short id and a readable name, e.g.

     ```yaml
     dogs:
       - id: rex
         name: "Rex (left neighbour, no. 12)"
       - id: bella
         name: "Bella (right neighbour, no. 16)"
     ```

   Save with **Ctrl+O**, **Enter**, exit with **Ctrl+X**.

## 8. Calibrate the loudness (dB)

A digital microphone only knows "relative" loudness. To get real dB(A) you compare it
once with a sound level meter:

1. Put the meter (or phone app, set to **A weighting**, "Fast" or "Slow") right next to
   the Pi's microphone.
2. Play a steady, fairly loud sound near both: a "pink noise" or "white noise" video
   on a speaker, a vacuum cleaner or a hair dryer. Aim for 65–80 dB(A) on the meter.
3. Run a live meter to check it's steady and not clipping:

   ```bash
   bark calibrate
   ```

   (Ctrl+C to stop.)
4. With the sound still playing, read the meter, e.g. 74.5, and run:

   ```bash
   bark calibrate --reference 74.5
   ```

   It measures for 10 seconds and writes `calibration_offset_db` into `config.yaml`.
   The number must be **your meter's reading at that moment**: the value sets every dB
   in the log. Seconds more than 3 dB off the steady level (a knock, a voice) are
   ignored; if the sound wasn't steady enough, nothing is saved and it tells you.
5. Run `bark calibrate` again: the readings should now match the meter within about
   1–2 dB.

Re-calibrate if you change the microphone, its position or the gain. Without
calibration the system still works; the dB values are then only comparable to each
other, not to bylaw limits.

## 9. Test it

Run the detector in the foreground with verbose output:

```bash
bark -v run
```

Each half second you see the level and the dog score:

```
22:01:37  level  68.2 dB(A)  dog 0.91  (Bark)
```

Play a dog barking video on your phone near the microphone (or wait for the real dogs).
When the barking stops for 4 seconds a line `BARK ...` appears and a row is added to
the database `data/barks.db`. Press **Ctrl+C** to stop.

You can also test on a recording (16-bit PCM WAV; convert other formats with
`ffmpeg -i in.m4a out.wav`):

```bash
bark analyze some-recording.wav --start "2026-12-14 21:30:00"     # just print
bark analyze some-recording.wav --start "2026-12-14 21:30:00" --log   # also add to the log
```

## 10. Run it permanently

```bash
sudo systemctl enable --now barkdetector     # start now and at every boot
systemctl status barkdetector                # is it running?
journalctl -u barkdetector -f                # live output (Ctrl+C to leave)
```

It restarts automatically if it crashes or the microphone is unplugged and replugged
(after 10 s). After editing `config.yaml`: `sudo systemctl restart barkdetector`.
To stop it: `sudo systemctl stop barkdetector` (and `disable` to not start at boot).

## 11. Teach it which dog is which

After a day or two you will have a few dozen clips logged as `unknown`.

1. **Label** clips. On the Pi with headphones/speaker plugged into the Pi:

   ```bash
   bark label
   ```

   It plays each clip and asks:

   ```
   (3/41) 2026-12-13T22:01:37  7 barks  peak 71.8 dB(A)  guess: unknown (0.00)
   [1] Rex (left neighbour)  [2] Bella (right neighbour)  [o] not a dog  [m] several dogs  [r] replay  [s] skip  [q] quit
   ```

   * Press `o` for false alarms (e.g. a door, a shout): it learns to recognise those too
     and logs them as `not_a_dog`, which reports ignore.
   * Press `m` when both dogs bark together; those clips are not used for training.
   * No speaker on the Pi? Copy the clips to your computer to listen
     (`scp -r pi@barkpi.local:~/dog-barking-detector/data/clips .`) and either run
     the project on your computer (section 17) or add labels by hand with SQL:
     `sqlite3 data/barks.db "INSERT OR REPLACE INTO labels (clip, label) VALUES ('2026-12-13/2026-12-13_22-01-37.wav', 'rex')"`.
   * Tip: you probably know which dog it was when you hear it live. Write down the time,
     then use `bark label --newest`.

   Aim for **10–20 clips per dog** to begin with (at least 3 each).

2. **Train**:

   ```bash
   bark train
   ```

   ```
   Training examples: Rex (left neighbour): 14, Bella (right neighbour): 11, not_a_dog: 4
   Model saved. Estimated accuracy (leave-one-out): 93%
   Re-identified 87 episodes in the log (85 changed).
   ```

   The running service picks up the new model within 10 minutes (or restart it).
   The whole log is re-identified; your manual labels always win.

3. **Improve over time**: once in a while run `bark label --unknown` (only clips the
   model wasn't sure about), then `bark train` again. More labels = better accuracy.

If accuracy stays below ~80% the dogs probably sound alike: consider two microphones
(section 3), which adds direction.

## 12. The web dashboard

`bark run` (and therefore the service) also starts a small web server. Open it in any
browser on your home network:

* on the Pi: **http://barkpi.local:8080** (or http://*the-pi's-IP*:8080)
* on the Mac: **http://localhost:8080**

The detector prints the exact addresses when it starts
(`Web dashboard: http://localhost:8080  or  http://barkpi.local:8080 …`).

| Tab | What it shows |
|---|---|
| **Live** | The sound level right now, "Barking" or "Quiet", today's count per dog and the last bark. Two charts cover the last 10 minutes: the sound level and the dog score (how sure the detector is that it hears a dog), with barking episodes shaded. A third chart, **What the microphone hears**, shows the main sound of every moment (dogs, people, traffic, birds, music, wind, household, background) as coloured lanes. Below them are the latest bark events and the latest sounds. Everything updates every half second. A red banner appears if the microphone delivers silence. **Stop listening** (at the top) pauses detection until you start it again, or for 15 minutes, 1 hour or 4 hours, so you can play clips without the microphone logging them; nothing is recorded meanwhile, and restarting `bark run` always listens again. |
| **Day** | One day at a time (← → or pick a date), in barks, events or seconds of barking: totals, the busiest hour and minute, barks **per hour**, barks **per minute** over the whole day, and barks per minute for one hour (click an hour in either chart to zoom in). Below: every kind of sound heard that day, per hour, and the most heard sounds. |
| **Log** | **Bark events** / **All sounds** switch at the top. Every event, filtered by dates, dog, minimum loudness, night only or not labelled yet, and sorted by time, loudness, length or number of barks. **▶** plays the clip. The **Label** column sets the right dog, and **Train dog model** retrains on your labels and re-identifies the whole log. The running detector picks up the new model straight away. **Export CSV** saves the filtered list. **All sounds** lists every sound the classifier heard (filter by date, kind, name or loudness), also exportable. |
| **Reports** | For today, 7, 30 or 90 days, all time or your own dates, in events, barks or minutes of barking. Shows a summary per dog (including night-time barking and the loudest level), a chart per day (per week for long periods), a chart by time of day with night hours shaded, a weekday × hour map, the 10 loudest and 10 longest events, and all sounds per day and by time of day with a table of every sound type heard. **Print / PDF** gives a clean printout to hand over. |
| **Data** | Download a **full backup** (.zip with the database, clips and dog model), the database alone (.db) or CSV files of the bark events, sounds and labels. **Upload** a backup, .db or CSV from another machine to merge it into this log (see [17.5](#175-moving-from-the-mac-to-a-pi-later)). |

Settings, in `config.yaml`:

```yaml
web:
  enabled: true        # false = no dashboard
  host: "0.0.0.0"      # reachable from other devices; "127.0.0.1" = this computer only
  port: 8080
```

Anyone on your home network can open the dashboard, label clips and retrain the model;
there is no password. That's fine on a home network. Don't forward the port on your
router to the internet. To see it away from home, use a VPN such as Tailscale.

**Without the detector:** `bark web` serves the Log and Reports tabs for the data in
this folder, without listening. That's handy on a laptop with a copy of the Pi's
`data/` folder. The Live tab then explains that it needs `bark run`.

**Try it without a microphone:** `bark run --simulate recording.wav` plays a
recording in real time as if the microphone heard it. Events go into the log, so use a
copy of the project (or a separate `config.yaml` with its own `storage` paths) if you
don't want them in your real log.

### Read the log and reports in the terminal

**Summary:**

```bash
bark report                         # last 7 days
bark report --days 30
bark report --since 2026-12-01 --csv summary.csv   # + daily summary for a spreadsheet
```

It shows, per dog: number of episodes, barks, minutes of barking, episodes at night
and the loudest level; then a per-day table, barks by hour of day and the 10 loudest
episodes.

### The database

Everything is in the SQLite file **`data/barks.db`**. It has:

* **`episodes`**: one row per barking episode (columns below).
* **`labels`**: the dog you picked for each clip with `bark label`.
* **`sound_events`**: every sound loud enough to analyse, not only barks: when, how long,
  the main sound as named by YAMNet (`sound`, e.g. `Speech`, `Car`, `Bird`, `Dog`), its
  broad `category` (`dog`, `people`, `vehicles`, `animals`, `music`, `weather`, `things`,
  `background`), `peak_dba`, `avg_dba` and the highest `max_dog_score`. Consecutive
  half-second windows with the same main sound make one row. No audio is kept for these;
  turn it off with `storage: record_sounds: false`.
* **`daily_summary`** (a view): per day and dog, the number of episodes, barks, minutes
  of barking, night episodes, max and average dB(A).
* **`hourly_summary`** (a view): per hour of the day and dog.

| Column of `episodes` | Meaning |
|---|---|
| `id` | Row number |
| `start_time`, `end_time` | First and last bark of the episode, `YYYY-MM-DD HH:MM:SS` local time |
| `date`, `weekday`, `time`, `hour` | Same, split for easy filtering (`hour` is 0–23) |
| `duration_s` | Seconds from first to last bark |
| `barks` | Number of individual barks counted |
| `peak_dba` | Loudest moment, dB(A), 125 ms "Fast" like a sound level meter |
| `leq_dba` | Average (energy-equivalent) level during the barking, dB(A) |
| `dog`, `dog_name` | Which dog; `unknown` if not sure; `not_a_dog` if it learned it's a false alarm |
| `dog_confidence` | 0–1, how sure the identification is (1.0 = you labelled it) |
| `detector_score` | 0–1, how sure the AI is that it's a dog at all |
| `night` | 1 if it started during the night period set in `config.yaml` (default 22:00–07:00), else 0 |
| `clip` | The WAV clip, inside `data/clips/` (empty if clips are turned off) |

You can query the database at any time, even while the detector is running.

**1. With `bark query`** (read-only, so you can't break anything):

```bash
bark query "SELECT * FROM daily_summary"
```

```bash
bark query "SELECT * FROM daily_summary" --csv daily.csv      # save the result for Excel
```

Some useful queries:

```sql
-- Every episode at night, loudest first
SELECT start_time, dog_name, barks, peak_dba FROM episodes
WHERE night = 1 AND dog NOT IN ('not_a_dog', 'mixed') ORDER BY peak_dba DESC;

-- Barks per dog over the last 7 days
SELECT dog_name, COUNT(*) AS episodes, SUM(barks) AS barks, MAX(peak_dba) AS max_db
FROM episodes WHERE date >= date('now', '-6 days') AND dog NOT IN ('not_a_dog', 'mixed')
GROUP BY dog;

-- Barking per weekday and dog
SELECT weekday, dog_name, SUM(barks) AS barks FROM episodes
WHERE dog NOT IN ('not_a_dog', 'mixed') GROUP BY weekday, dog ORDER BY barks DESC;

-- Episodes louder than 70 dB(A) between 22:00 and 07:00 in December
SELECT start_time, dog_name, peak_dba, duration_s FROM episodes
WHERE night = 1 AND peak_dba > 70 AND date BETWEEN '2026-12-01' AND '2026-12-31';

-- Longest barking sessions
SELECT start_time, dog_name, duration_s, barks FROM episodes ORDER BY duration_s DESC LIMIT 10;
```

Run one by putting it in quotes after `bark query`. Write it on a single line, without
the `--` comment.

**2. With the `sqlite3` command line tool.** It comes with macOS, and `install.sh`
installs it on the Pi:

```bash
sqlite3 -header -column data/barks.db "SELECT * FROM daily_summary"
```

Use `sqlite3` to correct data too, for example
`DELETE FROM episodes WHERE id = 42`. On the Pi, stop the service first
(`sudo systemctl stop barkdetector`) and make a copy of `barks.db`.

**3. With a graphical app** on your computer, such as **DB Browser for SQLite** (free,
<https://sqlitebrowser.org>, Mac/Windows/Linux) or TablePlus. Copy the database from
the Pi first:

```bash
scp pi@barkpi.local:~/dog-barking-detector/data/barks.db .
```

**4. As a CSV for Excel / Numbers:**

```bash
bark export barks.csv                     # every episode
bark export barks-dec.csv --since 2026-12-01
```

The dashboard's **Data** tab downloads the same files with one click, and also the
whole database (`.db`) or a full backup (`.zip`).

To reach the files from Windows/Mac without the terminal you can use an SFTP app
(WinSCP, Cyberduck, FileZilla) to `barkpi.local` with your Pi username and password.

## 13. Tuning

All settings are in `config.yaml` (every option with its default is listed in
`barkdetector/config.py`). Restart the service after changes.

| Problem | Change |
|---|---|
| Other noises are logged as barks | Raise `detection.score_threshold` to 0.4–0.5; set `min_windows: 2`; label them `o` and retrain. |
| Real barks are missed | Lower `score_threshold` to 0.2; lower `min_level_db`; increase mic gain or move the mic closer. Use `bark -v run` to see the scores of real barks. |
| One long barking session is split into many rows | Increase `merge_gap_s` (e.g. 8). |
| Distant dogs (not your neighbours') are logged | Raise `min_level_db` (e.g. 55). With a trained model, they often come out as `unknown`. |
| Too many `unknown` | Label more clips; lower `identification.min_confidence` to 0.5. |
| Pi too slow / audio overflow messages | Use a Pi 4 or 5; `samplerate: 16000`; `hop_s: 1.0`. |

## 14. Maintenance

* **Disk space:** clips use ~30 KB per second of barking (mono). Clips older than
  `keep_clips_days` (60) are deleted automatically, except the ones you labelled.
  The database is never trimmed. Check space with `df -h`.
* **Back up** now and then: **Full backup** in the dashboard's Data tab, `bark backup`
  (writes `bark-backup_<date>.zip`), or copy `data/` (e.g. `scp -r` or a USB stick).
* **Correct time** matters for the log. The Pi sets its clock from the internet (NTP)
  at boot; keep it on the network. Check with `timedatectl`. (Without internet the
  Pi 4 has no clock battery; a Pi 5 can take a small RTC battery.)
* **SD cards wear out** with 24/7 use. A good card lasts years at this low write rate;
  a USB SSD is even better.
* **Updates:** `sudo apt update && sudo apt full-upgrade` monthly, then reboot.

## 15. Troubleshooting

| Symptom | Fix |
|---|---|
| `The microphone delivers pure silence` (Mac) | macOS blocks the mic for the app you run bark in. See [section 17.3](#173-microphone-permission-settings), step 3. Check with `bark mic-test`. |
| Mic works but levels are very low (Mac) | Raise **System Settings › Sound › Input** volume to ~75%, then recalibrate. |
| `PortAudioError: Error querying device` / `Invalid sample rate` | Check `audio.device` with `bark devices`; try `samplerate: 16000` (only 16000, 32000 and 48000 are supported); unplug/replug the mic. |
| `No TensorFlow Lite runtime found` | Use Raspberry Pi OS **64-bit**. Re-run `./install.sh`. |
| `YAMNet model not found` | Re-run `./install.sh` (needs internet), or download the two files listed in it into `models/`. |
| Level stays around the same value whatever happens | Run `bark mic-test`. Wrong input device, or gain at 0 in `alsamixer`. |
| `CLIPPING` in `bark calibrate` | Lower the gain in `alsamixer` or on the interface. |
| Service not running | `journalctl -u barkdetector -n 50` shows the error. |
| `bark label` plays nothing | Plug headphones/speaker into the Pi (Pi 5 has no headphone jack: use a USB or HDMI audio device), or label from your computer. |

**Labelling on your computer instead of the Pi:** see
[Running on a Mac](#17-running-on-a-mac), section 17.4.

## 16. Privacy, legal and using the log

*This is general information, not legal advice. Check the rules where you live.*

* The system records sound around your home. It keeps **only short clips when a dog
  is detected**, never continuous audio, and everything stays on the Pi. The
  `sound_events` table only holds the *type* of other sounds (e.g. "Speech") with time
  and loudness, never what was said; turn it off with `record_sounds: false`. Point the
  microphones at the yards where the dogs are, not at neighbours' windows, and set
  `save_clips: false` if you don't want any audio kept (dog identification then can't
  be trained).
* Laws on recording differ by country/state. Recording ambient noise from your own
  property is generally allowed in many places, but capturing other people's private
  conversations may not be. Delete clips that contain people talking.
* Most municipalities have a noise or animal-control bylaw about persistent barking,
  often with stricter night-time rules. The `report` output (dates, times, duration,
  number of barks, dB(A), night episodes) and the clips are the kind of records they
  usually ask you to keep. A log made with a calibrated meter is more convincing; the
  phone-app calibration is an approximation.
* Talking to the neighbours first, with a few facts from the report, often solves the
  problem faster than a complaint.

## 17. Running on a Mac

Yes, the whole thing runs on a Mac, including an Apple Silicon MacBook Air (M1–M4).
It's a good way to **try it out tonight** without buying anything: the built-in
microphone works. For listening **24/7 for weeks**, a Raspberry Pi is still the better
choice, because a laptop goes to sleep, gets moved around and needs to stay plugged in.
You can start on the Mac and move to a Pi later (section 17.5).

### 17.1 What you need

* macOS 13 (Ventura) or newer.
* **Python 3.10 or newer.** The `python3` that comes with macOS is 3.9 and is too old.
  The installer uses Homebrew to install Python 3.12 if it doesn't find a newer one.
  If you don't have Homebrew, install it first from <https://brew.sh>, or install
  Python from <https://www.python.org/downloads/macos/>.
* Internet access once, to download the packages and the 4 MB YAMNet model.
* Optional but better: a USB microphone at a window facing the dogs (see section 3).
  The built-in microphone is fine to start with if the laptop sits near that window.
* Optional: a sound level meter or a phone app, for calibration (section 8).

Nothing else is needed: the audio library (PortAudio) comes inside the Python package
on macOS, and `afplay`, used to play clips when labelling, is built into macOS.

### 17.2 Install

Open **Terminal** (Applications › Utilities) and run:

```bash
cd ~/projects/dog-barking-detector        # wherever the project folder is
./install-mac.sh
```

It creates `.venv/` with the Python packages, downloads the model into `models/`,
creates `config.yaml` and ends with `YAMNet OK`.

It also adds the `bark` command to `~/.zshrc`. It works from any folder, but only in
Terminal windows opened after the install. In a window that was already open, run:

```bash
source ~/.zshrc
```

If you get `zsh: command not found: bark`, run `./install-mac.sh` again, then the
command above.

Every `bark ...` command in this README now works the same on the Mac.

### 17.3 Microphone, permission, settings

1. List the microphones:

   ```bash
   bark devices
   ```

   ```
   > 1 MacBook Air Microphone, Core Audio (1 in, 0 out)
   ```

2. In `config.yaml` (open it with `open -e config.yaml`) set:

   ```yaml
   audio:
     device: "MacBook Air Microphone"   # or part of your USB mic's name
     samplerate: 48000
     channels: 1                        # the built-in mic gives one channel
   ```

   Also give the dogs their names under `dogs:`.
3. Check the microphone works:

   ```bash
   bark mic-test
   ```

   The first time, macOS asks **"Terminal would like to access the microphone"**: click
   **Allow**. Clap or talk: the meter should move and it should end with `OK: the
   microphone works`. If it says **PROBLEM: the microphone delivers pure silence**, macOS
   is blocking the microphone for the app you typed the command in:
   * Open **System Settings › Privacy & Security › Microphone** and turn on that app
     (Terminal, iTerm, Visual Studio Code…).
   * Not in the list, or you clicked Don't Allow before? Run `tccutil reset Microphone`,
     then `bark mic-test` again and click **Allow**.
   * **Quit the app completely (Cmd+Q) and reopen it.** The permission only takes effect
     after a restart.

   `bark run` and `bark calibrate` also stop with this message when the mic is blocked.
4. Microphone level: **System Settings › Sound › Input**, select the microphone and set
   the input volume to about 75% (`bark mic-test` warns if it's below 40%). Fix it there
   and don't change it after calibrating. Turn off any
   "voice isolation" / noise reduction mode for the mic (Control Centre › Mic Mode),
   because it filters out barking.
5. Calibrate (section 8), then test with `bark -v run` (section 9).
6. While `bark run` runs, open the dashboard at **http://localhost:8080** (section 12).
   The first time, macOS may ask whether Python may **accept incoming network
   connections**. Click **Allow** to open the dashboard from your phone too, or **Deny**
   to use it only on the Mac itself.

### 17.4 Keep it listening: sleep and auto-start

A Mac stops listening when it sleeps. In particular, **closing the lid puts a MacBook to
sleep**, unless it's plugged into power *and* an external display.

* Keep it **plugged in with the lid open** (you can dim the screen to zero).
* In **System Settings › Battery › Options**, turn on **"Prevent automatic sleeping on
  power adapter when the display is off"**.
* Start the detector with `caffeinate`, which stops the Mac from going to sleep while it
  runs:

  ```bash
  cd ~/projects/dog-barking-detector && caffeinate -i .venv/bin/python -m barkdetector run
  ```

  Leave that Terminal window open; Ctrl+C stops it.

**Auto-start when you log in (optional):**

```bash
./install-mac.sh --service
```

This installs a login agent (`~/Library/LaunchAgents/com.barkdetector.plist`). The
agent runs the detector in the background with `caffeinate`, restarts it if it stops,
and writes its output to `data/barkdetector.log`:

```bash
tail -f data/barkdetector.log
```

Check that file once after starting. Every 10 minutes it prints an `alive: level …`
line. macOS may not let a background program use the microphone: if the log shows
**"The microphone delivers pure silence"**, the agent is blocked. In that case use the
Terminal + `caffeinate` method above.

To stop and remove the login agent:

```bash
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.barkdetector.plist
```

```bash
rm ~/Library/LaunchAgents/com.barkdetector.plist
```

After editing `config.yaml`, restart it with
`launchctl kickstart -k gui/$(id -u)/com.barkdetector`.

**Labelling on the Mac** is easier than on a Pi: `bark label` plays the clips through
the Mac's speakers. If the detector runs on a Pi, copy its data to the Mac, then label
and train there:

```bash
scp -r pi@barkpi.local:~/dog-barking-detector/data .
```

Then send your labels back to the Pi and train there. The Pi's own database is not
replaced, so nothing it logged in the meantime is lost:

```bash
scp data/barks.db pi@barkpi.local:~/labelled.db          # on the Mac
```

```bash
bark import-labels ~/labelled.db && bark train           # on the Pi
```

### 17.5 Moving from the Mac to a Pi later

Everything you collect is in `data/`: the log, the clips, your labels and the trained
dog model. The easiest way to take it along:

1. On the Mac, open the dashboard's **Data** tab and click **Full backup (.zip)**
   (or run `bark backup`).
2. On the Pi, once it runs, open **http://barkpi.local:8080/#data**, choose that file
   under **Upload** and click **Upload and merge** (or copy the .zip over and run
   `bark import bark-backup_….zip`).

The backup is **merged** into the Pi's log: what the Pi already recorded is kept, rows
that are already there are skipped (uploading twice is harmless), labels set on the Pi
win, and the dog model is only copied if the Pi has none yet. A `.db` file or the CSV
exports can be uploaded the same way, but they carry no audio clips or dog model.

Alternatively copy the `data/` folder into the project folder on the Pi before its first
start. Either way, re-run the calibration
on the Pi, because the microphone is different. The dog model keeps working, but
re-check its accuracy after a few days. If it trained on one microphone and the Pi
uses two (`channels: 2`), run `bark train` again on the Pi.

## 18. Project layout

```
dog-barking-detector/
├── README.md               this file
├── install.sh              one-shot installer for the Pi
├── install-mac.sh          installer for macOS (--service = start at login)
├── requirements.txt        Python dependencies
├── config.example.yaml     settings template (copied to config.yaml)
├── deploy/
│   ├── barkdetector.service  systemd service template (Pi)
│   └── com.barkdetector.plist  login agent template (Mac)
├── barkdetector/           the program (python -m barkdetector …)
│   ├── __main__.py         command line: run, web, devices, mic-test, calibrate, analyze, label, train, reidentify, report, query, export, backup, import
│   ├── config.py           all settings and their defaults
│   ├── audio.py            resampling, A-weighted dB, WAV files
│   ├── classifier.py       YAMNet dog detection (TensorFlow Lite)
│   ├── detector.py         live listening loop, episodes, clip saving
│   ├── features.py         dog voice fingerprint, bark counting, direction
│   ├── identify.py         which-dog classifier (k-nearest neighbours)
│   ├── logbook.py          the SQLite database (tables, views, queries)
│   ├── miccheck.py         bark mic-test, blocked/quiet mic diagnosis
│   ├── live.py             live state shared by the detector and the dashboard
│   ├── webserver.py        web dashboard server (JSON API, live stream, clips)
│   ├── webui/              the dashboard page (index.html, app.js, style.css)
│   └── tools.py            calibrate, label, train, report
├── models/                 YAMNet model (downloaded by install.sh)
└── data/                   created at run time
    ├── barks.db            THE LOG (SQLite: episodes, labels, summary views)
    ├── dog_model.json      trained dog identification
    └── clips/YYYY-MM-DD/   audio clips
```
