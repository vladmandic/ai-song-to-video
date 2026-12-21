rm -rf socials.log project/toon
uv run socials init \
  --account toon --season s01 \
  --audio samples/song-californication.mp3 \
  --image samples/char-toon.jpg \
  --episodes 5 --episode-duration 15
uv run socials madmom --account toon --season s01
uv run socials audio --account toon --season s01
uv run socials image --account toon --season s01
uv run socials asr --account toon --season s01 --align

uv run socials prompts     --account toon --season s01  # per-episode video prompts
uv run socials caption     --account toon --season s01  # social post captions
uv run socials video       --account toon --season s01  # generate the episodes
