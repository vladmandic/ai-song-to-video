#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$ROOT/tmp"
SONG="$ROOT/project/bryce-vine/s01/audio/bryce-vine-s01-song.mp3"
OUT="$TMP/bryce-vine-s01-full.mp4"

BASE="-hide_banner -nostdin -nostats -loglevel error -y"

# build concat list
LIST="$TMP/concat.txt"
: > "$LIST"
for f in "$TMP"/{01..13}.mp4; do
  printf "file '%s'\n" "$f" >> "$LIST"
done

# 1. concat (stream copy; re-encode fallback if demuxer rejects it)
CONCAT="$TMP/_concat.mp4"
if ! ffmpeg $BASE -f concat -safe 0 -i "$LIST" -c copy "$CONCAT" 2>/dev/null; then
  echo "concat stream-copy failed; re-encoding" >&2
  ffmpeg $BASE -f concat -safe 0 -i "$LIST" -c:v libx264 -crf 20 -c:a aac "$CONCAT"
fi

# 2. replace audio with the full song
MUXED="$TMP/_muxed.mp4"
ffmpeg $BASE -i "$CONCAT" -i "$SONG" \
  -map 0:v:0 -map 1:a:0 -c:v copy -c:a aac -shortest "$MUXED"

# 3. compress to AV1 with av1_nvenc
ffmpeg $BASE -i "$MUXED" \
  -c:v av1_nvenc -preset p7 -tune hq -multipass fullres -rc vbr -cq 42 -b:v 0 \
  -pix_fmt p010le -spatial-aq 1 -temporal-aq 1 -aq-strength 8 -rc-lookahead 32 \
  -c:a aac -b:a 128k "$OUT"

rm -f "$LIST" "$CONCAT" "$MUXED"
echo "done -> $OUT"
