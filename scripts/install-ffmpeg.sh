#!/usr/bin/env bash
# Install ffmpeg on a runner, giving up on a stalled mirror and trying again.
#
# The whole thing normally takes about 35 seconds. When the mirror hangs, apt
# waits far longer than the step is allowed, so one bad connection used to cost
# the whole step. Only the downloads are cut short: killing apt while it
# unpacks could leave dpkg half configured.
#
# Three tries of 75 seconds and the unpacking fit the callers' five minutes.
set -euo pipefail

for try in 1 2 3; do
  if sudo timeout -k 5 75 sh -c \
    'apt-get update -qq && apt-get install -y -qq --download-only ffmpeg'; then
    exec sudo apt-get install -y -qq --no-download ffmpeg
  fi
  echo "ffmpeg download try $try of 3 failed or stalled"
done
exit 1
