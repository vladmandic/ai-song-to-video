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