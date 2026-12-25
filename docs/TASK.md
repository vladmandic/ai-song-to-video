# episodic music video generator

goal is to create all-in-one solution that creates short episodic music video clips for multiple social accounts and songs.
everything here is an idea and i'm open to better alternatives and suggestions. lets iterate on it until we find the best approach.

example structure:
- project/config.json: contains main configuration
- project/<account>/config.json: 
- project/<account>/<season>/config.json: contains season-specific configuration
- project/<account>/<season>/audio/: contains audio file and audio analysis
- project/<account>/<season>/prompt/: contains prompt files for generating content for the specific season
- project/<account>/<season>/image/: contains all image assets for the specific season
- project/<account>/<season>/video/: contains all output media for the specific account in a format <season>-<episode>-<account>-<song>.mp4

### notes

- all code should be in app/
- all requirements are managed by uv
- all checks are done with ruff, ty, pyrefly
- all tests should be placed under tests/ and use pytest for execution
- use openai compatible llm for analysis and prompt generation: default is <http://localhost:8080>
- season is in format `s01-s99` and episode is in format `e01-e99`
- default provider and model: pixverse v7 (reference-to-video; character image
  passed as subject reference image + short description in the prompt)
- an episode is ~15s and is generated with a single model call; its prompt
  describes 3-5 internal sequences
- always use app/logger.py for logging, do not use asserts or prints
- submodule client/ should be used for interacting with external providers to generate media content such as images, videos, and audio.
- submodule lyrics/ should be used for extracting lyrics from audio files.
- folder samples/ contains example audio and account image files

## workflows

each workflow item should be a separate module that can be executed independently and reused across different projects and seasons

### 1. initialize project

- provide main llm endpoint info
- provide account name and create project/<account>/config.json with main configuration
- create initial season folder structure under project/<account>/<season>/ with config.json, audio/, prompt/, image/, and video/ directories
- pick a season
- provide initial audio file (saves to project/<account>/<season>/audio/)
- provide initial character image file (saves to project/<account>/<season>/image/)
- provide optional style image file (saves to project/<account>/<season>/image/)
- provide desired number of episodes for the season and duration of each episode
- choose a video model info and save it in project/<account>/<season>/config.json  
  provider, model name, resolution, aspect ratio, etc.
- provide hint for the season's theme or plot

### 2. analyze audio

run ffmpeg to generate full-track spectrogram
> ffmpeg -y -i song.mp3 -lavfi "showspectrumpic=s=1536x512:mode=combined:color=magma:scale=log:legend=1" spec_full.png

run ffmpeg to generate loudness / dynamics telemetry
> ffmpeg -hide_banner -nostats -i song.mp3 -af loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json -f null -

run ffmpeg to generate stereo / energy checks

> ffmpeg -hide_banner -nostats -i song.mp3 -af "ebur128=peak=true,ametadata=print:key=lavfi.r128.M:file=-" -f null -

implementation note: `ametadata=print:file=-` produced no output in current
ffmpeg builds; `app/ffmpeg.py` instead parses the ebur128 filter's `M:` log
lines from stderr and writes the parsed dump to `audio/analysis/ebur128.txt`.

feed audio analysis results into llm for further insights: what's the genre, mood, tempo, key, energy, and any notable sections or transitions?

based on the audio analysis results, create from-to timecodes that are recommended for each episode (note the earlier selected desired episode duration and number of episodes per season)
use ffmpeg to extract the recommended segments for each episode based on the timecodes
> ffmpeg -y -i song.mp3 -ss <start_time> -to <end_time> -c copy episode_<episode_number>.mp3

### 3. run audio asr

using lyrics submodule

demucs audio to get clear vocals
> python -m cli.split --compile --save --format mp3 samples/pop.mp3  

extract vocals using qwen3-asr using best guess genre from the previous step
> python -m cli.lyrics --genre pop --output samples/pop-qwen.json samples/pop-vocals.mp3  

### 4. analyze image

feed character image into llm for style and character analysis

### 5. generate prompts

use llm to generate prompts for each episode of the season:
- input: audio analysis results, image analysis results (char and optional style), optional season theme or plot hint, episode number
- output: prompt file for the episode saved in project/<account>/<season>/prompt/<season>-<episode>.txt

notes:
- each episode should have a unique and engaging visual narrative
- each episode should be split into multiple sequences with timecodes based on the audio analysis
- be creative and dynamic, this is short music video!
- consider visual storytelling that complements the audio and character style
- ensure prompts are specific enough to guide the video model effectively
- maintain consistency in visual style across episodes
- character does not have to appear in each sequence
- you can (but dont have to) use lyrics for a) lip-sync guidance, b) visual storytelling cues, or c) enhancing the narrative of the music video

### 6. generate caption

use llm to generate suggest short post text (for example instagram post with caption and hashtags)

### 7. generate video

using client submodule

use video model to generate video for each episode (single model call per episode):
- input: prompt file for the episode, character image for the season passed as
  reference image (type subject) together with a short character description
- output: video file saved in project/<account>/<season>/video/<season>-<episode>-<account>-<song>.mp4
- track per-episode generation status in video/manifest.json (job id, model,
  credits, timestamp, status) and only retry failed episodes on rerun
- a --preview option generates one episode at low resolution to validate the pipeline cheaply
- one season = one song; the song audio is never uploaded to the provider

### 7a. enhance with dlss

optional local step between video generation and finalize, using the
`dlss` submodule (neural render denoise/sharpen, frame generation,
super-resolution upscaling):
- input: the raw provider render in video/raw/<season>-<episode>.mp4; the
  provider original is preserved as <season>-<episode>.provider.mp4 and every
  run enhances from that backup
- the operation chain, the nr knobs (intensity, colour, local tone, skin
  structure) and the vsr scale / fg factor come from the season config
  `dlss_*` fields (edited in the ui dlss tab); the output encoder and rate
  follow the project codec settings and the compute device is
  the shared project settings device
- output replaces the raw render in place (dlss output has no audio track, so
  this runs before 7b); a <season>-<episode>.dlss.json sidecar records the
  options + provider/output sha256 so unchanged episodes are skipped

### 7a-bis. watermark

optional mark burned into the raw provider renders, run as the FIRST step of
the finalize workflow (before the re-mux), on a per-season config:
- input: the raw provider render in video/raw/<season>-<episode>.mp4; the
  provider original is preserved as <season>-<episode>.provider.mp4 (shared
  with the dlss backup) and every run re-burns from that backup
- the image, position (eight anchored placements or a seeded-random spot),
  scale (fraction of the render width), opacity (0..1) and padding (edge
  inset fraction for the anchored position) come from the season config
  `watermark_*` fields (edited in the ui watermark tab); the
  burn is one ffmpeg overlay pass with no audio, the encoder and rate follow
  the project codec settings
- a <season>-<episode>.watermark.json sidecar records the options +
  provider/output sha256 so episodes already carrying exactly this mark are
  skipped; re-finalizing after a burn re-muxes/re-compresses the changed raw

### 7b. reattach music

the provider returns silent video; reattach the episode's original mp3 segment
(from audio/ episode segments) as the audio track of the generated clip
(ffmpeg: video from provider, audio from segment, -c:v copy)

### 7c. compress

compressed provider output may be low quality; re-encode the result with
hardware AV1 (av1_nvenc, tune hq, vbr cq 35, spatial+temporal aq) and copy
the audio stream:
> ffmpeg -n -i input.mp4 -c:v av1_nvenc -preset p7 -tune hq -multipass fullres
  -rc vbr -cq 35 -b:v 0 -pix_fmt p010le -spatial-aq 1 -temporal-aq 1
  -aq-strength 10 -rc-lookahead 32 -c:a copy output.mp4

### 8. create api server

should cover all functions so all workflows can be accessed and executed using REST client
use fastapi and pydantic for request validation and response modeling

### 9. create client interface

design and develop a web client that can be used end-to-end!
spend time and make it look modern and user-friendly.
note that i like neumorphism design style for the web client.
use vite with typescript for the web client setup and development.

### 10. ui code quality

- add eslint to the web client to enforce consistent code style and catch
  potential issues (hooks rules, unhandled promises) early
- `npm run lint` runs as part of the standard web checks

### 11. ui theme support

- light/dark theme switch in the ui
- default follows the system preference (prefers-color-scheme)
- manual choice is persisted per browser (localStorage)

### 12. ui pipeline management

everything below is managed from the web ui, end-to-end, for any account/season:

- file inputs: upload song/images through the ui, or paste a server-side path
- global settings management: edit the llm endpoint info (model, base url) and
  per-season config (provider/model, resolution, aspect ratio, episode count
  and duration, theme) from the ui; settings view for project-level config
- run the entire pipeline: create season, analyze audio, extract vocals and
  lyrics (asr), analyze/generate images insights, create prompts, generate
  captions, produce videos - as one orchestrated chain and as individual steps
- view results of every pipeline step: analysis artifacts (spectrogram,
  loudness, episode timecodes), asr output, image analysis, prompts, captions,
  video manifest, and the llm/provider request-response audit trails
- edit step results where applicable: prompts and captions are editable in the
  ui (video regeneration then picks up the edited prompts normally)
- delete accounts and seasons from the ui (with confirmation; blocked while a
  run is in flight)
