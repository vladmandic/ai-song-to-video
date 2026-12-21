rm -rf socials.log project/dancer
uv run socials init \
  --account dancer --season s01 \
  --audio samples/song-in_the_air_tonight.mp3 \
  --image samples/char-sensual.jpg \
  --episodes auto --episode-duration 20
uv run socials madmom --account dancer --season s01
uv run socials audio --account dancer --season s01
uv run socials image --account dancer --season s01
uv run socials asr --account dancer --season s01 --align
uv run socials prompts --account dancer --season s01 --ref-audio
uv run socials caption --account dancer --season s01
uv run socials video --account dancer --season s01 --ref-audio
