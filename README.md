# Nest Adhan

Plays the adhan on a Google Nest / Google Home speaker at each prayer time, with a phone web app to control it.
Runs on a Mac on the same Wi-Fi as the speaker. Python standard library only, no accounts, nothing leaves your home network.

## Features
- Prayer times computed locally (PrayTimes algorithm). Default: ISNA angles (15°), Hanafi Asr. DST is handled automatically.
- Turn each prayer on/off, set a volume per prayer, separate Fajr recording.
- Today's times, countdown to the next prayer, Hijri date.
- Test and Stop buttons; upload your own adhan from your phone.
- Add to your iPhone home screen (Safari → Share → Add to Home Screen).
- `speaker` command line tool: `speaker say "Dinner is ready"`, `speaker volume 40`, `speaker stop`.

## Setup (macOS)
1. Find your speaker's address:
   ```bash
   dns-sd -B _googlecast._tcp
   ```
   Then use its IP address (from your router app) or its `<id>.local` name.
2. Copy the settings file and fill it in (speaker address and your latitude/longitude):
   ```bash
   cp local.env.example local.env
   ```
3. Install (no password needed; runs as two login items):
   ```bash
   ./install.sh
   ```
4. Open `http://<your-mac-name>.local:8767` on your phone.
5. Upload an adhan recording in the app (none are included in this repo).

Settings are saved in `~/Library/Application Support/Kitchen Speaker/data/settings.json`.
Re-run `./install.sh` after changing any code.

## Notes
- macOS Local Network privacy blocks unsigned Python (e.g. Homebrew) from reaching the speaker, so the services
  run on Apple's own `python3` (Command Line Tools).
- The control endpoints of the speaker service only accept requests from the Mac itself. The phone app on port
  8767 is open to your local network, so only run it on a network you trust.
- The Google Cast protocol is implemented by hand (TLS + protobuf framing) using the Default Media Receiver.

## License
MIT
