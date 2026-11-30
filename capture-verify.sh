#!/bin/bash
# Capture the verify page: run desktop browser attempts until one reaches
# the consent page (QR downgrade -> SMS/voice) so the patched consent probe
# saves the full verify page source + controls and clicks Try Again once.
# Stops early when a new verify-*.html appears in runs/. Max 4 attempts.
cd /home/hatch/workspace/storebot/farm/gmail-farm || exit 1
export GMAIL_FARM_CHROME_BIN=/home/hatch/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome
BEFORE=$(ls runs/verify-*.html 2>/dev/null | wc -l)
for i in 1 2 3 4; do
  echo "=== capture-verify attempt $i $(date +%H:%M:%S) ===" | tee -a /tmp/capture-verify.log
  /home/hatch/farmbot/.venv/bin/python gmail_farm.py --count 1 --browser --no-qr-pause >> /tmp/capture-verify.log 2>&1
  NOW=$(ls runs/verify-*.html 2>/dev/null | wc -l)
  echo "verify files: before=$BEFORE now=$NOW" | tee -a /tmp/capture-verify.log
  if [ "$NOW" -gt "$BEFORE" ]; then
    echo "CAPTURED: new verify page saved" | tee -a /tmp/capture-verify.log
    break
  fi
  sleep 5
done
echo "capture-verify done $(date +%H:%M:%S)" | tee -a /tmp/capture-verify.log
