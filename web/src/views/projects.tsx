import type { CSSProperties } from "preact";
import { useCallback, useEffect, useRef, useState } from "preact/hooks";

import { apiKeySignal, api, type Character, type InitRequest, type Project, type SeasonDefaults, type SeasonSummary } from "../api";
import {
  Card,
  CheckField,
  ErrorText,
  Field,
  Icon,
  RangeField,
  TextArea,
  TextField,
  TypedConfirm,
  aspectLabel,
  splitLoraSpec,
  useTelaCatalog,
} from "../components";
import { Ico, type IcoGlyph } from "../icons";
import { PROVIDER_CATALOG, findModel, findProvider, snapMedia, snapSelection } from "../providers";
import { openSeason, showAll } from "../store";
import type { ComponentChildren } from "preact";

/** Native select wrapped in the shared field label layout. */
function SelectField(props: {
  label: string;
  value: string;
  options: string[];
  onInput: (v: string) => void;
  title?: string;
}) {
  return (
    <Field label={props.label}>
      <select
        value={props.value}
        title={props.title}
        onChange={(e) => props.onInput((e.target as HTMLSelectElement).value)}
      >
        {props.options.map((opt) => (
          <option value={opt}>{opt}</option>
        ))}
      </select>
    </Field>
  );
}

/* The hero's CTA is a virtual card in the project grid instead of a button:
   same openCreate handler, but it reads as "add a project here" and invites
   clicks better than a floating button. The hero keeps only the pipeline steps. */
function NewProjectCard(props: { onCreate: () => void }) {
  return (
    <button type="button" class="account-card add-card" onClick={props.onCreate}>
      <span class="add-card-mark">
        <Icon glyph={Ico.plus} />
      </span>
      <span class="add-card-body">
        <strong>new project</strong>
        <span class="muted">point a season at a track and a character image</span>
      </span>
    </button>
  );
}

export function ProjectsView() {
  // Reading the signal in render subscribes this component, so setting a new
  // API key re-fetches and recovers from 401s without a page reload.
  const apiKey = apiKeySignal.value;
  const [accounts, setAccounts] = useState<Project[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [deleting, setDeleting] = useState("");
  const [reloadTick, setReloadTick] = useState(0);
  const [accountSeasons, setAccountSeasons] = useState<Record<string, SeasonSummary[]>>({});
  // accounts whose character thumbnail is missing/failed: renders the card
  // without the thumb column so content can stretch
  const [thumbMissing, setThumbMissing] = useState<Record<string, boolean>>({});
  // reading the signal in render subscribes this component, so flipping the
  // topbar hidden-projects filter re-fetches immediately (null = follow the
  // server's --all default; the API call then omits the override)
  const allFilter = showAll.value;
  // the creation panel is opt-in: opened by the hero CTA (or shown by default
  // when there is nothing else to do) so the homepage stays uncluttered
  const [showCreate, setShowCreate] = useState(false);
  // dismissing the auto-opened empty-list card must stick until a project
  // is created again (see the render condition below)
  const [createDismissed, setCreateDismissed] = useState(false);
  const reload = useCallback(() => setReloadTick((t) => t + 1), []);

  const openCreate = useCallback(() => {
    setShowCreate(true);
    // wait for the panel to mount before scrolling to it
    setTimeout(
      () => document.getElementById("create-season")?.scrollIntoView({ behavior: "smooth" }),
      50,
    );
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    // a retried/refreshed fetch re-checks every thumbnail from scratch
    setThumbMissing({});
    api
      .projects(allFilter)
      .then(async (list) => {
        if (cancelled) return;
        setAccounts(list);
        setLoading(false);
        // resolve each account's seasons so the user can pick one explicitly
        setAccountSeasons({});
        const seasons: Record<string, SeasonSummary[]> = {};
        await Promise.all(
          list.map(async (p) => {
            try {
              seasons[p.account] = await api.seasons(p.account);
            } catch {
              seasons[p.account] = [];
            }
          })
        );
        if (!cancelled) setAccountSeasons(seasons);
      })
      .catch((err: Error) => {
        if (!cancelled) {
          setError(err.message);
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
    // apiKey re-triggers so a corrected key recovers from 401s without reload;
    // allFilter re-triggers so toggling the hidden-projects filter reloads
  }, [reloadTick, apiKey, allFilter]);

  return (
    <>
      <Hero />
      {/* the create form takes the page over: hide the project grid while it is open */}
      {loading ? (
        <Card>
          <p class="muted">loading projects…</p>
        </Card>
      ) : showCreate ? null : (
          <div class="accounts-grid">
            <NewProjectCard onCreate={openCreate} />
            {accounts.map((p) => {
              return (
                <div
                  class={`account-card ${thumbMissing[p.account] ? "no-thumb" : ""}`.trim()}
                  key={p.account}
                  // character-derived tint rides the --tint custom property;
                  // the CSS default (bg-raised) keeps untinted cards neutral
                  style={p.tint ? ({ "--tint": p.tint } as CSSProperties) : undefined}
                >
                  <AccountThumb
                    account={p.account}
                    onMissing={() =>
                      setThumbMissing((prev) => ({ ...prev, [p.account]: true }))
                    }
                  />
                  <div class="account-body">
                    <div class="account-head">
                      <strong>
                        <Icon glyph={Ico.account} /> {p.character || p.account}
                      </strong>
                      {deleting === p.account ? (
                          <button class="ico-btn" onClick={() => setDeleting("")}>
                            <Icon glyph={Ico.close} />
                            cancel
                          </button>
                      ) : (
                        <button
                          class="subtle small danger ico-btn"
                          onClick={() => setDeleting(p.account)}
                          title={`delete workspace ${p.account}`}
                        >
                          <Icon glyph={Ico.trash} />
                          delete
                        </button>
                      )}
                    </div>
                    <button
                      type="button"
                      class="muted account-path account-path-btn"
                      title={`open ${p.path} in the file manager`}
                      onClick={() => {
                        void api.revealProject(p.account).catch((err: Error) => setError(err.message));
                      }}
                    >
                      <Icon glyph={Ico.folder} /> {p.path}
                    </button>
                    {deleting === p.account ? (
                      <TypedConfirm
                        expected={p.account}
                        placeholder={`type ${p.account} to delete`}
                        onCancel={() => setDeleting("")}
                        onConfirm={async () => {
                          try {
                            await api.deleteProject(p.account, p.account);
                            setDeleting("");
                            reload();
                          } catch (err) {
                            setError((err as Error).message);
                            setDeleting("");
                          }
                        }}
                      />
                    ) : (
                      <div class="chips">
                        {(accountSeasons[p.account] ?? []).length > 0 ? (
                          (accountSeasons[p.account] ?? []).map((season) => (
                            <button
                              key={season.id}
                              class={`chip ico-btn${season.mode === "story" ? " chip-story" : ""}`}
                              title={`open season ${p.account}/${season.id}`}
                              onClick={() => openSeason(p.account, season.id)}
                            >
                              <Icon glyph={season.mode === "story" ? Ico.book : Ico.film} />
                              {season.id}
                              {season.has_final_video ? (
                                <span class="chip-final" title="final video ready">
                                  <Icon glyph={Ico.film} />
                                </span>
                              ) : null}
                            </button>
                          ))
                        ) : (
                          <span class="muted">no projects yet — use the new project card</span>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
      )}
      <ErrorText error={error} />
      {/* never auto-open the create form next to a fetch error — the
          empty-looking list may just be a failed load. Closing the
          auto-opened card must actually dismiss it: track the dismissal
          instead of only clearing the explicit CTA flag */}
      {showCreate || (!loading && !error && accounts.length === 0 && !createDismissed) ? (
        <CreateProjectCard
          // closing the form always returns to the project list
          onClose={() => {
            setShowCreate(false);
            setCreateDismissed(true);
          }}
          onCreated={() => {
            setCreateDismissed(false);
            reload();
          }}
        />
      ) : null}
    </>
  );
}

/** First-run orientation: two modes side by side, split by a separator -
 * the audio-driven pipeline on the left, story mode on the right - each with
 * its own animated graphic (equalizer vs. typing story lines). */
function Hero() {
  return (
    <section class="hero">
      <div class="hero-col">
        <div class="hero-copy">
          <h2>Audio driven</h2>
          <p class="hero-sub">Turn a song into episodic music videos.</p>
          <p>
            Point a season at a track and a character image. Each season is
            analyzed into numbered episodes, drafted into visual prompts and
            captions, then rendered as short vertical clips by your video
            provider.
          </p>
        </div>
        <ul class="hero-eq" aria-hidden="true">
          <li />
          <li />
          <li />
          <li />
          <li />
          <li />
          <li />
          <li />
          <li />
        </ul>
      </div>
      <span class="hero-split" aria-hidden="true" />
      <div class="hero-col">
        <div class="hero-copy hero-story">
          <h2>Story mode</h2>
          <p class="hero-sub">Tell episodic stories.</p>
          <p>
            Story mode runs a season entirely on text and visuals: set the tone
            and episode lengths, the guides draft story beats per episode, and
            the provider renders and scores each clip.
          </p>
        </div>
        <div class="hero-story-anim" aria-hidden="true">
          <span class="story-line" />
          <span class="story-line" />
          <span class="story-line" />
          <span class="story-line" />
          <span class="story-caret" />
        </div>
      </div>
    </section>
  );
}

export function CreateProjectCard(props: {
  onCreated: () => void;
  /** when set, renders a cancel button that hides the panel again */
  onClose?: () => void;
}) {
  // five sections; all start expanded, collapse state is remembered
  const [collapsed, setCollapsed] = useState<{
    basic: boolean;
    season: boolean;
    story: boolean;
    tweaks: boolean;
    provider: boolean;
  }>(() => {
    const initial: {
      basic: boolean;
      season: boolean;
      story: boolean;
      tweaks: boolean;
      provider: boolean;
    } = {
      basic: false,
      season: false,
      story: false,
      tweaks: false,
      provider: false,
    };
    for (const key of Object.keys(initial) as (keyof typeof initial)[]) {
      try {
        const stored = localStorage.getItem(`create-collapsed:${key}`);
        if (stored !== null) initial[key] = stored === "1";
      } catch {
        /* storage unavailable: collapse is best-effort */
      }
    }
    return initial;
  });
  const toggle = (section: keyof typeof collapsed) => {
    const next = !collapsed[section];
    setCollapsed({ ...collapsed, [section]: next });
    try {
      localStorage.setItem(`create-collapsed:${section}`, next ? "1" : "0");
    } catch {
      /* storage unavailable: collapse is best-effort */
    }
  };
  const [form, setForm] = useState(defaultForm());
  const story = form.mode === "story";
  // the validated-caps entry of the current provider/model selection; undefined
  // for free-form values outside the catalog (validated mode then falls back
  // to the manual fields until the selection is re-picked)
  const mediaCaps = findModel(form.provider, form.provider_model);
  // derived episode count shown while typing (story mode): the server derives
  // the same ceil(total / episode_duration) at init time
  const storyEpisodes = (() => {
    const t = Number(form.total_duration);
    const d = Number(form.episode_duration);
    return t > 0 && d > 0 ? Math.ceil(t / d) : 0;
  })();
  // upload-or-path: a picked file is uploaded first and its returned server
  // path replaces the corresponding text field at submit time
  const [audioFile, setAudioFile] = useState<File | null>(null);
  const [imageFile, setImageFile] = useState<File | null>(null);
  const [styleFile, setStyleFile] = useState<File | null>(null);
  // every char-* image on the server (offered under "existing" character
  // source); the selected character carries its own account, so this is a
  // global list fetched once when the form mounts
  const [characters, setCharacters] = useState<Character[]>([]);
  // checkpoint/lora dropdown listings from the selected models folder; the
  // stored values are merged in so an off-folder value never disappears
  const telaCatalog = useTelaCatalog(form.tela_models_dir);
  const loraSpec = splitLoraSpec(form.tela_lora);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  // the server-side project defaults (project/defaults.json): they prefill the
  // provider + tweaks sections on load; "set default" persists the current
  // values of a section, "reset" restores the stored ones into the form
  const [defaults, setDefaults] = useState<SeasonDefaults | null>(null);
  const [defaultsBusy, setDefaultsBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api
      .getDefaults()
      .then((d) => {
        if (cancelled) return;
        setDefaults(d);
        setForm((f) => applyDefaultsToForm(f, d));
      })
      .catch(() => setDefaults(null));
    return () => {
      cancelled = true;
    };
  }, []);

  /** PUT one section's values as the project defaults. */
  async function saveDefaults(body: Partial<SeasonDefaults>) {
    setDefaultsBusy(true);
    setError("");
    setMessage("");
    try {
      const res = await api.putDefaults(body);
      setDefaults((prev) => ({ ...(prev ?? ({} as SeasonDefaults)), ...body }));
      setMessage(res.message);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setDefaultsBusy(false);
    }
  }

  // the form stores the tela numbers as strings; convert for the PUT body
  const providerDefaultsFromForm = (): Partial<SeasonDefaults> => ({
    provider: form.provider,
    provider_model: form.provider_model,
    resolution: form.resolution,
    aspect_ratio: form.aspect_ratio,
    video_backend: form.video_backend,
    tela_mode: form.tela_mode,
    tela_models_dir: form.tela_models_dir,
    tela_checkpoint: form.tela_checkpoint,
    tela_lora: form.tela_lora,
    tela_width: Number(form.tela_width) || 0,
    tela_height: Number(form.tela_height) || 0,
    tela_steps: Number(form.tela_steps) || 0,
    tela_spark: form.tela_spark,
    tela_upscaler: form.tela_upscaler,
    tela_extra_args: form.tela_extra_args,
  });

  const tweaksDefaultsFromForm = (): Partial<SeasonDefaults> => ({
    text_share_min: form.text_share_min,
    text_share_max: form.text_share_max,
    narrative_share_min: form.narrative_share_min,
    narrative_share_max: form.narrative_share_max,
    cuts_min: form.cuts_min,
    cuts_max: form.cuts_max,
    character_min: form.character_min,
    character_max: form.character_max,
  });

  // the character picker follows the same hidden-projects filter as the grid
  const allFilter = showAll.value;
  useEffect(() => {
    let cancelled = false;
    api
      .characters(allFilter)
      .then((list) => {
        if (!cancelled) setCharacters(list);
      })
      .catch(() => {
        if (!cancelled) setCharacters([]);
      });
    return () => {
      cancelled = true;
    };
  }, [allFilter]);

  function set<K extends keyof InitForm>(key: K, value: InitForm[K]) {
    setForm({ ...form, [key]: value });
  }

  // validated mode keeps the form inside the catalog: every provider/model
  // pick snaps the resolution/aspect values to what the resolved model takes
  const enterValidated = () => {
    const snap = snapSelection(form.provider, form.provider_model, form.resolution, form.aspect_ratio);
    setForm({
      ...form,
      provider_mode: "validated",
      provider: snap.provider,
      provider_model: snap.model,
      resolution: snap.resolution,
      aspect_ratio: snap.aspectRatio,
    });
  };
  const pickProvider = (provider: string) => {
    const snap = snapSelection(provider, form.provider_model, form.resolution, form.aspect_ratio);
    setForm({
      ...form,
      provider: snap.provider,
      provider_model: snap.model,
      resolution: snap.resolution,
      aspect_ratio: snap.aspectRatio,
    });
  };
  const pickModel = (model: string) => {
    const snap = snapMedia(form.provider, model, form.resolution, form.aspect_ratio);
    setForm({ ...form, provider_model: model, resolution: snap.resolution, aspect_ratio: snap.aspectRatio });
  };

  async function submit(e: Event) {
    e.preventDefault();
    setError("");
    setMessage("");
    // validate locally BEFORE any upload: an empty season would upload into
    // the wrong directory and still fail the init call
    const sea = form.season.trim();
    const existing = form.char_source === "existing";
    if (existing && !form.existing_char) {
      setError("pick a character");
      return;
    }
    // an existing character carries its own account in its server path
    const acc = existing ? form.existing_char.split("/")[0] : form.account.trim();
    if (!existing && !/^[a-z0-9_-]+$/.test(acc)) {
      setError("account must be lowercase letters/digits/-/_ only (e.g. bryce-vine)");
      return;
    }
    if (!/^[a-z0-9_-]+$/.test(sea)) {
      setError("season must be lowercase letters/digits/-/_ only (e.g. s01, full)");
      return;
    }
    if (!story && !form.audio.trim() && !audioFile) {
      setError("song audio is required");
      return;
    }
    if (!existing && !form.image.trim() && !imageFile) {
      setError("character image is required");
      return;
    }
    const durationTrimmed = form.episode_duration.trim();
    let duration: number;
    if (durationTrimmed === "") {
      duration = 15;
    } else {
      if (!/^\d+(\.\d+)?$/.test(durationTrimmed)) {
        setError("episode duration must be a number between 0 and 600 seconds");
        return;
      }
      const n = Number(durationTrimmed);
      if (!Number.isFinite(n) || n <= 0 || n > 600) {
        setError("episode duration must be a number between 0 and 600 seconds");
        return;
      }
      duration = n;
    }
    // local backend (tela): the size/steps knobs must be plain integers in
    // range before anything is uploaded
    const localTela = form.video_backend === "local";
    let tela: { width: number; height: number; steps: number } | null = null;
    if (localTela) {
      const w = Number(form.tela_width);
      const h = Number(form.tela_height);
      const st = Number(form.tela_steps);
      if (
        !/^(\d+)$/.test(form.tela_width) ||
        !/^(\d+)$/.test(form.tela_height) ||
        !/^(\d+)$/.test(form.tela_steps) ||
        w < 64 ||
        w > 8192 ||
        h < 64 ||
        h > 8192 ||
        st < 1 ||
        st > 64
      ) {
        setError("tela size must be 64-8192 px and steps 1-64");
        return;
      }
      tela = { width: w, height: h, steps: st };
    }
    // story mode: the episode count is derived as ceil(total / duration) and
    // validated against the 99-episode cap before anything is uploaded
    let totalDuration = 0;
    let episodes: number | "auto";
    if (story) {
      const totalTrimmed = form.total_duration.trim();
      if (!/^\d+(\.\d+)?$/.test(totalTrimmed)) {
        setError("total duration must be a number of seconds");
        return;
      }
      const n = Number(totalTrimmed);
      if (!Number.isFinite(n) || n <= 0) {
        setError("total duration must be a number of seconds");
        return;
      }
      totalDuration = n;
      episodes = Math.ceil(n / duration);
      if (episodes > 99) {
        setError("total duration / episode duration derives more than 99 episodes");
        return;
      }
    } else {
      const episodesTrimmed = form.episodes.trim().toLowerCase();
      if (episodesTrimmed === "auto") {
        episodes = "auto";
      } else if (form.episodes.trim() === "") {
        episodes = 8;
      } else {
        // Number() would accept "0x10"/"1e2": only plain decimal digits mean
        // an episode count here
        if (!/^\d+$/.test(form.episodes.trim())) {
          setError("episodes must be an integer between 1 and 99, or \"auto\"");
          return;
        }
        const n = Number(form.episodes);
        if (!Number.isInteger(n) || n < 1 || n > 99) {
          setError("episodes must be an integer between 1 and 99, or \"auto\"");
          return;
        }
        episodes = n;
      }
    }
    setBusy(true);
    try {
      // upload picks go to the season dirs first; init consumes the paths
      let audio = form.audio;
      // an existing character is already on the server: reuse its path as-is
      let image = form.char_source === "existing" ? form.existing_char : form.image;
      let style = form.style_image;
      if (audioFile) {
        setMessage("uploading audio…");
        audio = await api.uploadFile(acc, sea, "audio", audioFile);
      }
      if (imageFile && form.char_source === "new") {
        setMessage("uploading character image…");
        image = await api.uploadFile(acc, sea, "image", imageFile);
      }
      if (styleFile) {
        setMessage("uploading style image…");
        style = await api.uploadFile(acc, sea, "style_image", styleFile);
      }
      setMessage("");
      const body: InitRequest = {
        account: acc,
        season: sea,
        audio: story ? "" : audio,
        image,
        style_image: style,
        episodes,
        episode_duration: duration,
        mode: form.mode,
        story_tone: form.story_tone,
        ...(story
          ? {
              total_duration: totalDuration,
              sound_direction: form.sound_direction,
              arc_style: form.arc_style,
            }
          : {}),
        provider: form.provider,
        provider_model: form.provider_model,
        resolution: form.resolution,
        aspect_ratio: form.aspect_ratio,
        video_backend: form.video_backend,
        ...(localTela && tela
          ? {
              tela_mode: form.tela_mode,
              tela_models_dir: form.tela_models_dir,
              tela_checkpoint: form.tela_checkpoint,
              tela_lora: form.tela_lora,
              tela_width: tela.width,
              tela_height: tela.height,
              tela_steps: tela.steps,
              tela_spark: form.tela_spark,
              tela_upscaler: form.tela_upscaler,
              tela_extra_args: form.tela_extra_args,
            }
          : {}),
        prompt_hints: form.prompt_hints,
        system_instructions: form.system_instructions,
        prompt_instructions: form.prompt_instructions,
        character_name: form.character_name,
        text_share_min: Math.min(form.text_share_min, form.text_share_max),
        text_share_max: Math.max(form.text_share_min, form.text_share_max),
        narrative_share_min: Math.min(form.narrative_share_min, form.narrative_share_max),
        narrative_share_max: Math.max(form.narrative_share_min, form.narrative_share_max),
        cuts_min: Math.min(form.cuts_min, form.cuts_max),
        cuts_max: Math.max(form.cuts_min, form.cuts_max),
        character_min: Math.min(form.character_min, form.character_max),
        character_max: Math.max(form.character_min, form.character_max),
      };
      const res = await api.initSeason(acc, body);
      setMessage(res.message);
      // jump straight into the new season's workspace tab; the home grid is
      // only the entry point, not the landing page of a fresh project
      openSeason(acc, sea);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div id="create-season">
      <form class="form-stack" onSubmit={submit}>
        <div class="row" style={{ justifyContent: "space-between" }}>
          <h2 style={{ margin: 0 }}>new project</h2>
          {props.onClose ? (
            <button
              class="ico-btn"
              type="button"
              onClick={props.onClose}
              title="close"
            >
              <Icon glyph={Ico.close} />
              cancel
            </button>
          ) : null}
        </div>
        <FormSection
          title="basics"
          icon={<Icon glyph={Ico.account} />}
          collapsed={!!collapsed.basic}
          onToggle={() => toggle("basic")}
        >
          <div class="field">
            <label>character *</label>
            <div class="mode-switch" role="group" aria-label="character source">
              <button
                type="button"
                class={`mode-opt${form.char_source === "new" ? " on" : ""}`}
                aria-pressed={form.char_source === "new"}
                onClick={() => set("char_source", "new")}
              >
                <Icon glyph={Ico.plus} /> new
              </button>
              <button
                type="button"
                class={`mode-opt${form.char_source === "existing" ? " on" : ""}`}
                aria-pressed={form.char_source === "existing"}
                title="reuse a character image that already exists on the server"
                onClick={() => set("char_source", "existing")}
              >
                <Icon glyph={Ico.image} /> existing
              </button>
            </div>
            {form.char_source === "existing" ? (
              <>
                <select
                  aria-label="existing character"
                  value={form.existing_char}
                  onChange={(e) => set("existing_char", e.currentTarget.value)}
                  style={{ marginTop: "14px" }}
                >
                  <option value="">pick a character…</option>
                  {characters.map((c) => (
                    <option key={c.image} value={c.image}>
                      {c.name} · {c.account}
                    </option>
                  ))}
                </select>
                <p class="hint">
                  {characters.length
                    ? "the account comes from the character; the image is already on the server"
                    : "no characters on the server yet — create one with a new project first"}
                </p>
              </>
            ) : null}
          </div>
          {form.char_source === "new" ? (
            <div class="field-row" style={{ marginTop: "18px" }}>
              <div>
                <TextField
                  label="account"
                  placeholder="myacc"
                  value={form.account}
                  onInput={(v) => set("account", v)}
                />
                <p class="hint">a social account; creates a project folder</p>
              </div>
              <div>
                <FileField label="character image" icon={Ico.image} file={imageFile} onPick={setImageFile} />
                <TextField
                  label="character image path"
                  placeholder="/path/to/char.jpg"
                  value={form.image}
                  onInput={(v) => set("image", v)}
                />
              </div>
            </div>
          ) : null}
          <div class="field" style={{ marginTop: "12px" }}>
            <label>mode</label>
            <div class="mode-switch" role="group" aria-label="project mode">
              <button
                type="button"
                class={`mode-opt${form.mode === "audio" ? " on" : ""}`}
                aria-pressed={form.mode === "audio"}
                title="song-driven season"
                onClick={() => set("mode", "audio")}
              >
                <Icon glyph={Ico.music} /> audio driven
              </button>
              <button
                type="button"
                class={`mode-opt${form.mode === "story" ? " on" : ""}`}
                aria-pressed={form.mode === "story"}
                title="text-driven season"
                onClick={() => set("mode", "story")}
              >
                <Icon glyph={Ico.book} /> story mode
              </button>
            </div>
          </div>
        </FormSection>
        {form.mode === "audio" ? (
          <FormSection
            title="season"
            icon={<Icon glyph={Ico.music} />}
            collapsed={!!collapsed.season}
            onToggle={() => toggle("season")}
          >
          <div class="field">
            <TextField
              label="season id"
              placeholder="s01"
              value={form.season}
              onInput={(v) => set("season", v)}
            />
            <p class="hint">any lowercase name (s01, full)</p>
          </div>
          <div class="field-row">
            <div>
              <TextField
                label="episodes (n or auto)"
                placeholder="8"
                value={form.episodes}
                onInput={(v) => set("episodes", v)}
              />
              <p class="hint">&ldquo;auto&rdquo; splits the song into ~duration chunks</p>
            </div>
            <div>
              <TextField
                label="episode duration (s)"
                placeholder="15"
                value={form.episode_duration}
                onInput={(v) => set("episode_duration", v)}
              />
            </div>
          </div>
          <p class="hint" style={{ marginBottom: "10px" }}>
            media: upload a file, or paste a path that already exists on the server
          </p>
          <div class="field-row">
            <div>
              <FileField label="song audio *" icon={Ico.music} file={audioFile} onPick={setAudioFile} />
              <TextField
                label="song audio path (on server)"
                placeholder="/path/to/song.mp3"
                value={form.audio}
                onInput={(v) => set("audio", v)}
              />
            </div>
            <div>
              <FileField
                label="style image (optional)"
                icon={Ico.imageOutline}
                file={styleFile}
                onPick={setStyleFile}
              />
              <TextField
                label="style image path (optional)"
                value={form.style_image}
                onInput={(v) => set("style_image", v)}
              />
            </div>
          </div>
        </FormSection>
        ) : (
          <FormSection
            title="season"
            icon={<Icon glyph={Ico.book} />}
            collapsed={!!collapsed.season}
            onToggle={() => toggle("season")}
          >
            <div class="field">
              <TextField
                label="season id"
                placeholder="s01"
                value={form.season}
                onInput={(v) => set("season", v)}
              />
              <p class="hint">any lowercase name (s01, full); the mode is fixed at creation</p>
            </div>
            <div class="field-row">
              <div>
                <TextField
                  label="total duration (s)"
                  placeholder="900"
                  value={form.total_duration}
                  onInput={(v) => set("total_duration", v)}
                />
                <p class="hint">length of the story in seconds</p>
              </div>
              <div>
                <TextField
                  label="episode duration (s)"
                  placeholder="15"
                  value={form.episode_duration}
                  onInput={(v) => set("episode_duration", v)}
                />
                <p class="hint">
                  {storyEpisodes > 0
                    ? `derives ${storyEpisodes} episode${storyEpisodes === 1 ? "" : "s"}`
                    : "seconds per episode"}
                </p>
              </div>
            </div>
            <p class="hint" style={{ marginBottom: "10px" }}>
              media: upload a file, or paste a path that already exists on the server
            </p>
            <div class="field-row">
              <div>
                <FileField label="style image" icon={Ico.imageOutline} file={styleFile} onPick={setStyleFile} />
                <TextField
                  label="style image path"
                  value={form.style_image}
                  onInput={(v) => set("style_image", v)}
                />
              </div>
            </div>
          </FormSection>
        )}
        <FormSection
          title="story"
          icon={<Icon glyph={Ico.robot} />}
          collapsed={!!collapsed.story}
          onToggle={() => toggle("story")}
        >
          <div class="field-row">
            <div>
              <TextField
                label="story tone"
                placeholder="dark sci-fi with a hopeful undertone"
                value={form.story_tone}
                onInput={(v) => set("story_tone", v)}
              />
              <p class="hint">sets the narrative tone for guides and prompts</p>
            </div>
            {story ? (
              <div>
                <TextField
                  label="sound direction"
                  placeholder="ambient synth score, no vocals"
                  value={form.sound_direction}
                  onInput={(v) => set("sound_direction", v)}
                />
                <p class="hint">guides the provider-generated sound for each episode</p>
              </div>
            ) : null}
          </div>
          {story ? (
            <div class="field">
              <label>arc style</label>
              <select
                aria-label="arc style"
                value={form.arc_style}
                onChange={(e) => set("arc_style", e.currentTarget.value)}
              >
                <option value="episodic">episodic</option>
                <option value="serialized">serialized</option>
              </select>
              <p class="hint">
                episodic: each episode self-contained · serialized: one arc resumed across episodes
              </p>
            </div>
          ) : null}
          <div class="field-row">
            <div>
              <TextField
                label="character name (optional)"
                placeholder={'e.g. Rin "Sparrow" Kazama'}
                value={form.character_name}
                onInput={(v) => set("character_name", v)}
              />
            </div>
          </div>
            <span class="hint">
              fixes the character's name; leave empty to have an LLM invent one from the image
            </span>
            <TextField
              label="prompt hints (optional)"
              placeholder="season story/plot hints"
              value={form.prompt_hints}
              onInput={(v) => set("prompt_hints", v)}
            />
            <TextArea
              label="system instructions (prompts workflow)"
              placeholder="appended to every prompts-workflow system prompt (optional)"
              value={form.system_instructions}
              onInput={(v) => set("system_instructions", v)}
            />
            <TextArea
              label="prompt instructions (prompts workflow)"
              placeholder="appended to every prompts-workflow user prompt (optional)"
              value={form.prompt_instructions}
              onInput={(v) => set("prompt_instructions", v)}
            />
        </FormSection>
        <FormSection
          title="tweaks"
          icon={<Icon glyph={Ico.cogs} />}
          collapsed={!!collapsed.tweaks}
          onToggle={() => toggle("tweaks")}
        >
          <p class="hint" style={{ marginBottom: "10px" }}>
            each episode samples one value within each range when the prompts run
          </p>
          {story ? null : (
            <div class="tweak-row">
              <b>lyrics frequency</b>
              <RangeField
                label="min"
                min={0}
                max={100}
                value={String(form.text_share_min)}
                title="lower bound of the percent of lyric cues that may become on-screen lyrics text"
                onInput={(v) => set("text_share_min", clampTweak(v, 100))}
              />
              <RangeField
                label="max"
                min={0}
                max={100}
                value={String(form.text_share_max)}
                title="upper bound of the percent of lyric cues that may become on-screen lyrics text"
                onInput={(v) => set("text_share_max", clampTweak(v, 100))}
              />
            </div>
          )}
          <div class="tweak-row">
            <b>narrative frequency</b>
            <RangeField
              label="min"
              min={0}
              max={100}
              value={String(form.narrative_share_min)}
              title="lower bound of the percent of beats that may carry narrative caption text"
              onInput={(v) => set("narrative_share_min", clampTweak(v, 100))}
            />
            <RangeField
              label="max"
              min={0}
              max={100}
              value={String(form.narrative_share_max)}
              title="upper bound of the percent of beats that may carry narrative caption text"
              onInput={(v) => set("narrative_share_max", clampTweak(v, 100))}
            />
          </div>
          <div class="tweak-row">
            <b>camera cuts</b>
            <RangeField
              label="min"
              min={0}
              max={10}
              value={String(form.cuts_min)}
              title="lower bound of camera cuts per episode"
              onInput={(v) => set("cuts_min", clampTweak(v, 10))}
            />
            <RangeField
              label="max"
              min={0}
              max={10}
              value={String(form.cuts_max)}
              title="upper bound of camera cuts per episode"
              onInput={(v) => set("cuts_max", clampTweak(v, 10))}
            />
          </div>
          <div class="tweak-row">
            <b>character presence</b>
            <RangeField
              label="min"
              min={0}
              max={100}
              value={String(form.character_min)}
              title="lower bound of the percent of sequences featuring the character"
              onInput={(v) => set("character_min", clampTweak(v, 100))}
            />
            <RangeField
              label="max"
              min={0}
              max={100}
              value={String(form.character_max)}
              title="upper bound of the percent of sequences featuring the character"
              onInput={(v) => set("character_max", clampTweak(v, 100))}
            />
          </div>
          <DefaultsRow
            busy={defaultsBusy}
            hasDefaults={!!defaults}
            onSet={() => void saveDefaults(tweaksDefaultsFromForm())}
            onReset={() => defaults && setForm((f) => ({ ...applyDefaultsToForm(f, defaults), season: f.season }))}
          />
        </FormSection>
        <FormSection
          title="provider"
          icon={<Icon glyph={Ico.video} />}
          collapsed={!!collapsed.provider}
          onToggle={() => toggle("provider")}
        >
          <div class="field">
            <label>render backend</label>
            <div class="mode-switch" role="group" aria-label="render backend">
              <button
                type="button"
                class={`mode-opt${form.video_backend === "local" ? "" : " on"}`}
                aria-pressed={form.video_backend !== "local"}
                title="render through the provider API"
                onClick={() => set("video_backend", "online")}
              >
                <Icon glyph={Ico.network} /> online
              </button>
              <button
                type="button"
                class={`mode-opt${form.video_backend === "local" ? " on" : ""}`}
                aria-pressed={form.video_backend === "local"}
                title="render locally with the tela binary"
                onClick={() => set("video_backend", "local")}
              >
                <Icon glyph={Ico.cog} /> local
              </button>
            </div>
          </div>
          {form.video_backend === "local" ? (
            <>
              <div class="field">
                <label>local mode</label>
                <div class="mode-switch" role="group" aria-label="local mode">
                  <button
                    type="button"
                    class={`mode-opt${form.tela_mode === "serve" ? " on" : ""}`}
                    aria-pressed={form.tela_mode === "serve"}
                    title="boot a single tela serve daemon and submit every episode to it"
                    onClick={() => set("tela_mode", "serve")}
                  >
                    <Icon glyph={Ico.cog} /> serve
                  </button>
                  <button
                    type="button"
                    class={`mode-opt${form.tela_mode === "render" ? " on" : ""}`}
                    aria-pressed={form.tela_mode === "render"}
                    title="run a separate tela render process for each episode"
                    onClick={() => set("tela_mode", "render")}
                  >
                    <Icon glyph={Ico.video} /> render
                  </button>
                </div>
              </div>
              <div class="field-row">
                <TextField label="provider" value="tela" onInput={() => undefined} disabled />
                <TextField
                  label="model folder"
                  value={form.tela_models_dir}
                  onInput={(v) => set("tela_models_dir", v)}
                  title="--models"
                />
              </div>
              <SelectField
                label="model"
                value={form.tela_checkpoint}
                options={[...new Set([...telaCatalog.models, form.tela_checkpoint])]}
                onInput={(v) => set("tela_checkpoint", v)}
                title="--checkpoint"
              />
              <SelectField
                label="lora"
                value={loraSpec.name}
                options={[...new Set([...telaCatalog.loras, loraSpec.name])]}
                onInput={(v) => set("tela_lora", v + loraSpec.suffix)}
                title="--lora"
              />
              <div class="tweak-row">
                <b>tela size</b>
                <RangeField
                  label={`width ${form.tela_width}px`}
                  min={384}
                  max={1536}
                  step={32}
                  value={form.tela_width}
                  onInput={(v) => set("tela_width", v)}
                  title="--size width"
                />
                <RangeField
                  label={`height ${form.tela_height}px`}
                  min={384}
                  max={1536}
                  step={32}
                  value={form.tela_height}
                  onInput={(v) => set("tela_height", v)}
                  title="--size height"
                />
                <span class="size-ratio">{aspectLabel(form.tela_width, form.tela_height)}</span>
              </div>
              <div class="field-row">
                <TextField
                  label="steps"
                  type="number"
                  value={form.tela_steps}
                  onInput={(v) => set("tela_steps", v)}
                  title="--steps"
                />
              </div>
              <div class="row">
                <CheckField
                  label="spark"
                  checked={form.tela_spark}
                  onChange={(v) => set("tela_spark", v)}
                  title="--spark"
                />
                <CheckField
                  label="upscaler"
                  checked={form.tela_upscaler}
                  onChange={(v) => set("tela_upscaler", v)}
                  title="relayvsr:x2 upscaler"
                />
              </div>
              <TextArea
                label="extra arguments"
                value={form.tela_extra_args}
                onInput={(v) => set("tela_extra_args", v)}
                placeholder="--flag value …"
                title="additional `tela render` flags appended verbatim"
              />
            </>
          ) : (
            <>
              <div class="field">
                <label>model selection</label>
                <div class="mode-switch" role="group" aria-label="model selection">
                  <button
                    type="button"
                    class={`mode-opt${form.provider_mode === "validated" ? " on" : ""}`}
                    aria-pressed={form.provider_mode === "validated"}
                    title="dropdowns limited to the models the app has validated"
                    onClick={enterValidated}
                  >
                    <Icon glyph={Ico.check} /> validated
                  </button>
                  <button
                    type="button"
                    class={`mode-opt${form.provider_mode === "manual" ? " on" : ""}`}
                    aria-pressed={form.provider_mode === "manual"}
                    title="free-form provider/model/resolution/aspect input"
                    onClick={() => set("provider_mode", "manual")}
                  >
                    <Icon glyph={Ico.pencil} /> manual
                  </button>
                </div>
              </div>
              {form.provider_mode === "validated" && mediaCaps ? (
                <>
                  <div class="field-row">
                    <SelectField
                      label="provider"
                      value={form.provider}
                      options={PROVIDER_CATALOG.map((entry) => entry.provider)}
                      onInput={pickProvider}
                    />
                    <SelectField
                      label="model"
                      value={form.provider_model}
                      options={(findProvider(form.provider)?.models ?? []).map((entry) => entry.model)}
                      onInput={pickModel}
                    />
                  </div>
                  <div class="field-row">
                    <SelectField
                      label="resolution"
                      value={mediaCaps.resolutions.includes(form.resolution) ? form.resolution : mediaCaps.resolutions[0]}
                      options={mediaCaps.resolutions}
                      onInput={(v) => set("resolution", v)}
                    />
                    <SelectField
                      label="aspect ratio"
                      value={mediaCaps.aspectRatios.includes(form.aspect_ratio) ? form.aspect_ratio : mediaCaps.aspectRatios[0]}
                      options={mediaCaps.aspectRatios}
                      onInput={(v) => set("aspect_ratio", v)}
                    />
                  </div>
                </>
              ) : (
                <div class="field-row">
                  <TextField
                    label="provider"
                    value={form.provider}
                    onInput={(v) => set("provider", v)}
                  />
                  <TextField
                    label="provider model"
                    value={form.provider_model}
                    onInput={(v) => set("provider_model", v)}
                  />
                  <TextField
                    label="resolution"
                    value={form.resolution}
                    onInput={(v) => set("resolution", v)}
                  />
                  <TextField
                    label="aspect ratio"
                    value={form.aspect_ratio}
                    onInput={(v) => set("aspect_ratio", v)}
                  />
                </div>
              )}
            </>
          )}
          <DefaultsRow
            busy={defaultsBusy}
            hasDefaults={!!defaults}
            onSet={() => void saveDefaults(providerDefaultsFromForm())}
            onReset={() => defaults && setForm((f) => ({ ...applyDefaultsToForm(f, defaults), season: f.season }))}
          />
        </FormSection>
          <div class="row">
            <button class="accent big ico-btn" type="submit" disabled={busy}>
              <Icon glyph={Ico.plus} />
              {busy ? "creating…" : "create project"}
            </button>
            <span class="hint">next: open the season and run the pipeline</span>
          </div>
        <ErrorText error={error} />
        {message ? <p class="muted">{message}</p> : null}
      </form>
    </div>
  );
}

/** One standalone collapsible section of the create-project form: a raised
 *  panel like a card, but a top-level sibling of the other sections rather
 *  than nested inside them. */
function FormSection(props: {
  title: string;
  icon?: ComponentChildren;
  collapsed: boolean;
  onToggle: () => void;
  children: ComponentChildren;
}) {
  return (
    <section class={`card${props.collapsed ? " collapsed" : ""}${props.icon ? " spined" : ""}`}>
      <span class="formsec-dot" aria-hidden="true" />
      {props.icon ? (
        /* left spine: watermark icon and section title rotated 90° left both
           toggle collapse (same as the chevron); full text stays in a tooltip */
        <div class="card-spine">
          <button
            type="button"
            class="card-watermark card-spine-toggle"
            aria-expanded={!props.collapsed}
            aria-label={props.collapsed ? "expand section" : "collapse section"}
            title={props.collapsed ? "expand" : "collapse"}
            onClick={props.onToggle}
          >
            {props.icon}
          </button>
          <span
            class="card-spine-title"
            title={`${props.title} - click to ${props.collapsed ? "expand" : "collapse"}`}
            aria-hidden="true"
            onClick={props.onToggle}
          >
            {props.title}
          </span>
          <div class="card-spine-foot">
            <button
              type="button"
              class="card-collapse"
              aria-expanded={!props.collapsed}
              aria-label={props.collapsed ? "expand section" : "collapse section"}
              title={props.collapsed ? "expand" : "collapse"}
              onClick={props.onToggle}
            >
              <Icon glyph={props.collapsed ? Ico.chevronRight : Ico.chevronDown} />
            </button>
          </div>
        </div>
      ) : (
        /* no icon: plain card head */
        <div class="card-head">
          <h3>{props.title}</h3>
          <span class="card-head-actions">
            <button
              type="button"
              class="card-collapse"
              aria-expanded={!props.collapsed}
              aria-label={props.collapsed ? "expand section" : "collapse section"}
              title={props.collapsed ? "expand" : "collapse"}
              onClick={props.onToggle}
            >
              <Icon glyph={props.collapsed ? Ico.chevronRight : Ico.chevronDown} />
            </button>
          </span>
        </div>
      )}
      {!props.collapsed ? props.children : null}
    </section>
  );
}

/** Upload slot: a dashed dropzone card that opens the native file picker on
 *  click and accepts drag & drop. Same contract as before - onPick receives
 *  the picked (or dropped) file; the hidden input keeps keyboard access. */
function FileField(props: {
  label: string;
  icon: IcoGlyph;
  file: File | null;
  onPick: (f: File | null) => void;
}) {
  const [dragOver, setDragOver] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  return (
    <div class="field">
      <label>{props.label}</label>
      <div
        class={`dropzone${dragOver ? " drag-over" : ""}`}
        role="button"
        tabIndex={-1}
        title="click to browse, or drop a file here"
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          const f = e.dataTransfer?.files?.[0] ?? null;
          if (f) props.onPick(f);
        }}
      >
        <input
          ref={inputRef}
          type="file"
          style={{ display: "none" }}
          onChange={(e) => props.onPick((e.target as HTMLInputElement).files?.[0] ?? null)}
        />
        <span class="dropzone-head">
          <Icon glyph={props.icon} />
          {props.file ? "replace file" : "browse or drop file"}
        </span>
        {props.file ? (
          <span class="dropzone-file ico">
            <Icon glyph={Ico.checkCircle} />
            {props.file.name}
          </span>
        ) : null}
      </div>
    </div>
  );
}

/** Account-card full-height thumbnail: the newest character image, if the
 *  account has one. Calls onMissing on 404 / load errors so the card drops
 *  the thumb column and stretches the content. */
function AccountThumb(props: { account: string; onMissing: () => void }) {
  const [src, setSrc] = useState("");

  useEffect(() => {
    let objectUrl = "";
    let cancelled = false;
    api
      .fetchCharacterBlobUrl(props.account)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setSrc(url);
      })
      .catch(() => {
        if (!cancelled) props.onMissing();
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.account]);

  if (!src) return null;
  return <img class="account-thumb" src={src} alt={`${props.account} character`} />;
}

interface InitForm {
  account: string;
  season: string;
  mode: "audio" | "story";
  total_duration: string;
  audio: string;
  /** "new": upload/paste a fresh character image; "existing": reuse one of
   *  the account's char-* images (already on the server) via existing_char */
  char_source: "new" | "existing";
  existing_char: string;
  image: string;
  style_image: string;
  episodes: string;
  episode_duration: string;
  provider: string;
  provider_model: string;
  resolution: string;
  aspect_ratio: string;
  /** "validated": dropdowns limited to the catalog models; "manual": free-form fields */
  provider_mode: "validated" | "manual";
  /** "online": provider API; "local": tela binary on this machine */
  video_backend: "online" | "local";
  /** local sub-mode: "serve" (daemon) or "render" (per-episode) */
  tela_mode: "serve" | "render";
  tela_models_dir: string;
  tela_checkpoint: string;
  tela_lora: string;
  tela_width: string;
  tela_height: string;
  tela_steps: string;
  tela_spark: boolean;
  tela_upscaler: boolean;
  tela_extra_args: string;
  prompt_hints: string;
  story_tone: string;
  sound_direction: string;
  arc_style: string;
  system_instructions: string;
  prompt_instructions: string;
  character_name: string;
  text_share_min: number;
  text_share_max: number;
  narrative_share_min: number;
  narrative_share_max: number;
  character_min: number;
  character_max: number;
  cuts_min: number;
  cuts_max: number;
}

function defaultForm(): InitForm {
  return {
    account: "",
    season: "s01",
    mode: "audio",
    total_duration: "",
    audio: "",
    char_source: "new",
    existing_char: "",
    image: "",
    style_image: "",
    episodes: "8",
    episode_duration: "15",
    provider: "pixverse",
    provider_model: "v7",
    resolution: "720p",
    aspect_ratio: "9:16",
    provider_mode: "validated",
    video_backend: "online",
    tela_mode: "serve",
    tela_models_dir: "/mnt/models/tela",
    tela_checkpoint: "minimax-h3_singularity_ref2va_v3_pruned_int8.safetensors",
    tela_lora: "dmad_minimax_h3_4step_lora_critic_comfyui.safetensors:0.8:fold",
    tela_width: "1024",
    tela_height: "768",
    tela_steps: "8",
    tela_spark: true,
    tela_upscaler: false,
    tela_extra_args: "",
    prompt_hints: "",
    story_tone: "",
    sound_direction: "",
    arc_style: "episodic",
    system_instructions: "",
    prompt_instructions: "",
    character_name: "",
    text_share_min: 40,
    text_share_max: 80,
    narrative_share_min: 20,
    narrative_share_max: 50,
    character_min: 50,
    character_max: 80,
    cuts_min: 2,
    cuts_max: 6,
  };
}

/** clamp a slider's string input into 0..bound as a number */
function clampTweak(v: string, bound: number): number {
  const n = Math.round(Number(v) || 0);
  return Math.max(0, Math.min(bound, n));
}

/** Overlay the stored project defaults onto the create form: the provider
 *  section (backend + tela knobs) and the tweaks ranges. */
function applyDefaultsToForm(f: InitForm, d: SeasonDefaults): InitForm {
  return {
    ...f,
    provider: d.provider,
    provider_model: d.provider_model,
    resolution: d.resolution,
    aspect_ratio: d.aspect_ratio,
    video_backend: d.video_backend === "local" ? "local" : "online",
    tela_mode: d.tela_mode,
    tela_models_dir: d.tela_models_dir,
    tela_checkpoint: d.tela_checkpoint,
    tela_lora: d.tela_lora,
    tela_width: String(d.tela_width),
    tela_height: String(d.tela_height),
    tela_steps: String(d.tela_steps),
    tela_spark: d.tela_spark,
    tela_upscaler: d.tela_upscaler,
    tela_extra_args: d.tela_extra_args,
    text_share_min: d.text_share_min,
    text_share_max: d.text_share_max,
    narrative_share_min: d.narrative_share_min,
    narrative_share_max: d.narrative_share_max,
    cuts_min: d.cuts_min,
    cuts_max: d.cuts_max,
    character_min: d.character_min,
    character_max: d.character_max,
  };
}

/** "set default" / "reset" actions of one create-form section: set default
 *  persists the section's current values to the server, reset restores the
 *  stored ones back into the form fields. */
function DefaultsRow(props: {
  busy: boolean;
  hasDefaults: boolean;
  onSet: () => void;
  onReset: () => void;
}) {
  return (
    <div class="row" style={{ marginTop: "14px" }}>
      <button
        class="ico-btn"
        type="button"
        disabled={props.busy}
        onClick={props.onSet}
        title="use these values for new projects"
      >
        <Icon glyph={Ico.star} />
        set default
      </button>
      <button
        class="ico-btn"
        type="button"
        disabled={props.busy || !props.hasDefaults}
        onClick={props.onReset}
        title="restore these fields to the stored defaults"
      >
        <Icon glyph={Ico.undo} />
        reset
      </button>
    </div>
  );
}