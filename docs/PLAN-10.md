# PLAN-10: local video-render backend (tela)

status: done

Adds a per-season `video_backend` switch to the video workflow: `online`
(default) keeps the existing client-submodule provider flow untouched;
`local` assembles and executes `tela render` on this machine instead.
Delivered: `app/tela.py` (availability check, frame formula, fixed flags,
command assembly, execution), season-config `video_backend` + `tela_*`
fields with validation, serial local rendering in `app/video.py` with the
same manifest/wire-capture bookkeeping, init + API + server plumbing, web
backend switch + tela fields in the new-project form and the season
provider card, unit tests, README section.

Follow-up (2026-12-29): the local backend gained a `tela_mode` sub-mode
field (`serve`, the default, | `render`). `serve` boots one `tela serve`
daemon per video run carrying the model/pipeline defaults and submits each
episode to its `POST /v1/videos` API (data-URI reference, polled to
completion, mp4 downloaded, job deleted); `render` keeps the original
per-episode `tela render` flow. Wired through `app/tela.py` (ServeServer),
`app/video.py`, init/API/server plumbing, and the web UI provider panels.

Follow-up (2026-12-29): the local `model` and `lora` fields became
dropdowns of the safetensors in the model folder's `diffusion_models/` and
`loras/` subfolders. New `GET /api/v1/tela/models?models_dir=…` endpoint
(404 on a missing folder) plus a shared `useTelaCatalog` hook +
`SelectField`/`splitLoraSpec` helpers in `web/src/components.tsx`; the
stored value is always merged into the options and a lora's
`:strength:mode` suffix is preserved when switching files.

Follow-up (2026-12-29): tela width/height became range sliders
(384-1536 px, step 32) with the computed aspect ratio (shared
`aspectLabel` helper in `web/src/components.tsx`) shown beside them;
steps stays a number field.

Follow-up (2026-12-29): contention guard — when the season renders with
the local backend AND the project's LLM endpoint host is local
(`localhost`/`127.0.0.1`/`::1`/`local`), the video workflow POSTs
`/unload` on the LLM server root (new `llm_tools.unload`/
`is_local_endpoint`/`server_root` helpers) right before rendering, so
the LLM releases its weights and does not compete with tela for VRAM.
Best-effort: a failed unload only logs and the render proceeds (covers
both `tela_mode` serve and render, server runs and CLI alike).