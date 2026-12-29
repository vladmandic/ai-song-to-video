# docs

project documentation. kept up to date with every change.

- [../AGENTS.md](../AGENTS.md) - agent/human guide: environment, commands, coding rules, layout
- [TASK.md](TASK.md) - feature specification: episodic music video generator workflows
- [PLAN-1.md](PLAN-1.md) - implementation plan for workflow 1 (initialize project) and 2 (analyze audio)
- [PLAN-2.md](PLAN-2.md) - implementation plan for workflow 3 (audio asr) and 4 (analyze image)
- [PLAN-3.md](PLAN-3.md) - implementation plan for workflow 5 (generate prompts)
- [PLAN-4.md](PLAN-4.md) - implementation plan for workflows 6 (generate caption) and 7 (generate video)
- [PLAN-5.md](PLAN-5.md) - implementation plan for workflows 8 (create api server) and 9 (create client interface)
- [PLAN-UI.md](PLAN-UI.md) - implementation plan for workflows 10-12 (eslint, theme switch, full ui pipeline management)
- [PLAN-6.md](PLAN-6.md) - implementation plan for the madmom beat/downbeat analysis step
- [PLAN-7.md](PLAN-7.md) - implementation plan for the dlss render-enhancement step
- [PLAN-8.md](PLAN-8.md) - implementation plan for the watermark burn-in step
- [PLAN-9.md](PLAN-9.md) - implementation plan for story mode (text-driven seasons without input audio)
- [PLAN-10.md](PLAN-10.md) - implementation plan for the local video-render backend (tela)
- [PLAN-11.md](PLAN-11.md) - implementation plan for vidlab reference-media support (client + app)
- [PLAN-12.md](PLAN-12.md) - implementation plan for kie reference-to-video support (client + app)
- [PLAN-13.md](PLAN-13.md) - implementation plan for new-project validated/manual provider input modes

conventions:

- each implementation phase gets its own `PLAN-<n>.md` here and is updated as work progresses (status field at top)
- `TASK.md` changes are reflected in the matching `PLAN-<n>.md` scope
- when implementation lands, the affected plan status is updated to `done` with a short summary