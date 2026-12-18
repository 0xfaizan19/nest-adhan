#!/bin/bash
# Installs the Kitchen speaker service as a login item (LaunchAgent) for this user. No password needed.
# It runs on Apple's own signed python3: macOS Local Network privacy blocks unsigned Homebrew Python
# from reaching the speaker, but lets Apple's through. The code runs from a copy in
# ~/Library/Application Support because background jobs can't read ~/Documents.
set -e
cd "$(dirname "$0")"
# Your own settings live in local.env (not committed). See local.env.example.
[ -f local.env ] && . ./local.env
: "${CAST_HOST:?Set CAST_HOST in local.env (the speaker IP or .local name)}"
PREFIX="${LABEL_PREFIX:-local.nest-adhan}"
L=$PREFIX.kitchen-speaker
SUPPORT="$HOME/Library/Application Support/Kitchen Speaker"
AUDIO=/Users/Shared/kitchen-speaker
LOG="$HOME/Library/Logs/kitchen-speaker.log"
SYSPY=/Library/Developer/CommandLineTools/usr/bin/python3
[ -x "$SYSPY" ] || SYSPY=/usr/bin/python3
mkdir -p "$SUPPORT" "$AUDIO" "$HOME/Library/LaunchAgents"
cp castd.py "$SUPPORT/castd.py"
cat > "$HOME/Library/LaunchAgents/$L.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
 <key>Label</key><string>$L</string>
 <key>ProgramArguments</key><array><string>$SYSPY</string><string>-I</string><string>$SUPPORT/castd.py</string><string>$AUDIO</string></array>
 <key>EnvironmentVariables</key><dict><key>CAST_HOST</key><string>$CAST_HOST</string></dict>
 <key>RunAtLoad</key><true/>
 <key>KeepAlive</key><true/>
 <key>StandardOutPath</key><string>$LOG</string>
 <key>StandardErrorPath</key><string>$LOG</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$L" 2>/dev/null || true
for i in $(seq 1 30); do launchctl print "gui/$(id -u)/$L" >/dev/null 2>&1 || break; sleep 0.5; done
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/$L.plist"
sleep 2
curl -s --max-time 30 http://127.0.0.1:8766/status && echo "Kitchen speaker service is running."

# ---- Adhan app (phone app on port 8767, plays the adhan at prayer times) ----
A=$PREFIX.adhan
ALOG="$HOME/Library/Logs/adhan.log"
cp adhan.py adhan.html "$SUPPORT/"
mkdir -p "$SUPPORT/data"
cat > "$HOME/Library/LaunchAgents/$A.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
 <key>Label</key><string>$A</string>
 <key>ProgramArguments</key><array><string>$SYSPY</string><string>-I</string><string>$SUPPORT/adhan.py</string><string>$SUPPORT/data</string></array>
 <key>EnvironmentVariables</key><dict>
  <key>ADHAN_PLACE</key><string>${ADHAN_PLACE:-Makkah}</string>
  <key>ADHAN_LAT</key><string>${ADHAN_LAT:-21.4225}</string>
  <key>ADHAN_LON</key><string>${ADHAN_LON:-39.8262}</string>
 </dict>
 <key>RunAtLoad</key><true/>
 <key>KeepAlive</key><true/>
 <key>StandardOutPath</key><string>$ALOG</string>
 <key>StandardErrorPath</key><string>$ALOG</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$A" 2>/dev/null || true
for i in $(seq 1 30); do launchctl print "gui/$(id -u)/$A" >/dev/null 2>&1 || break; sleep 0.5; done
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/$A.plist"
sleep 2
curl -s --max-time 10 -o /dev/null -w "Adhan app: HTTP %{http_code} at http://$(scutil --get LocalHostName).local:8767\n" http://127.0.0.1:8767/
