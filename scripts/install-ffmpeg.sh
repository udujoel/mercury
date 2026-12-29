#!/usr/bin/env bash
# Verify the media tools before paid generation, installing them only when
# the runner does not already have a working pair.
#
# A stalled apt mirror used to cost the whole step. Only the downloads are
# cut short: killing apt while it unpacks could leave dpkg half configured.
# Three tries of 75 seconds and normal unpacking fit the five-minute step.
set -euo pipefail

binary_ready() {
  command -v "$1" >/dev/null 2>&1 && "$1" -version >/dev/null 2>&1
}

media_ready() {
  binary_ready ffmpeg && binary_ready ffprobe
}

if media_ready; then
  echo "ffmpeg and ffprobe already available; skipping apt"
  exit 0
fi

# Reinstall even if dpkg already considers ffmpeg installed: a binary may
# be missing or broken while the package still looks healthy to apt.
for try in 1 2 3; do
  if sudo timeout -k 5 75 sh -c \
    'apt-get update -qq && apt-get install -y -qq --reinstall --download-only ffmpeg'; then
    if sudo apt-get install -y -qq --reinstall --no-download ffmpeg && media_ready; then
      echo "ffmpeg and ffprobe verified"
      exit 0
    fi
    # Do not retry a failed unpack: it may have left dpkg half configured.
    echo "ffmpeg package installation or binary verification failed"
    break
  fi
  echo "ffmpeg download try $try of 3 failed or stalled"
done

# ffprobe is needed to inspect live compressed speech before WAV export can
# help. Name the missing/broken binary rather than blaming TTS credentials.
for binary in ffmpeg ffprobe; do
  if ! binary_ready "$binary"; then
    echo "::error::$binary is missing or not executable; media dependency setup failed."
  fi
done
echo "::error::FFmpeg/ffprobe setup failed; stopping before briefing generation."
exit 1
