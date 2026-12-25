import { useCallback, useEffect, useRef, useState } from "preact/hooks";

import { apiKeySignal, api, type AccountSummary, type InitRequest, type Project } from "../api";
import {
  Badge,
  Card,
  ErrorText,
  Icon,
  RangeField,
  TextArea,
  TextField,
  TypedConfirm,
} from "../components";
import { Ico, type IcoGlyph } from "../icons";
import { openSeason } from "../store";
import type { ComponentChildren } from "preact";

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
  const [accountSeasons, setAccountSeasons] = useState<Record<string, string[]>>({});
  const [summary, setSummary] = useState<AccountSummary[]>([]);
  // accounts whose character thumbnail is missing/failed: renders the card
  // without the thumb column so content can stretch
  const [thumbMissing, setThumbMissing] = useState<Record<string, boolean>>({});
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
    api
      .dashboard()
      .then((rows) => {
        if (!cancelled) setSummary(rows);
      })
      .catch(() => {
        if (!cancelled) setSummary([]);
      });
    return () => {
      cancelled = true;
    };
  }, [reloadTick, apiKey]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    // a retried/refreshed fetch re-checks every thumbnail from scratch
    setThumbMissing({});
    api
      .projects()
      .then(async (list) => {
        if (cancelled) return;
        setAccounts(list);
        setLoading(false);
        // resolve each account's seasons so the user can pick one explicitly
        setAccountSeasons({});
        const seasons: Record<string, string[]> = {};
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
    // apiKey re-triggers so a corrected key recovers from 401s without reload
  }, [reloadTick, apiKey]);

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
              const sum = summary.find((row) => row.account === p.account);
              return (
                <div
                  class={`account-card ${thumbMissing[p.account] ? "no-thumb" : ""}`.trim()}
                  key={p.account}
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
                        <Icon glyph={Ico.account} /> {p.account}
                      </strong>
                      {deleting === p.account ? (
                          <button class="subtle small ico-btn" onClick={() => setDeleting("")}>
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
                    <div class="muted account-path" title={p.path}>
                      {p.path}
                    </div>
                    {sum ? (
                      <div class="statline">
                        <span>
                          {sum.videos_done}/{sum.episodes_total} videos
                        </span>
                        {sum.failed_runs > 0 ? (
                          <Badge state={`${sum.failed_runs} failed run${sum.failed_runs > 1 ? "s" : ""}`} ok={false} />
                        ) : null}
                      </div>
                    ) : null}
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
                              key={season}
                              class="chip ico-btn"
                              title={`open season ${p.account}/${season}`}
                              onClick={() => openSeason(p.account, season)}
                            >
                              <Icon glyph={Ico.film} />
                              {season}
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

/** First-run orientation: what the app does, with an animated equalizer as
 * the visual anchor (the pipeline itself is listed on the season page). */
function Hero() {
  return (
    <section class="hero">
      <div class="hero-copy">
        <h2>Turn a song into episodic music videos.</h2>
        <p>
          Point a season at a track and a character image. Each season is analyzed into
          numbered episodes, drafted into visual prompts and captions, then rendered as
          short vertical clips by your video provider.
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
  // upload-or-path: a picked file is uploaded first and its returned server
  // path replaces the corresponding text field at submit time
  const [audioFile, setAudioFile] = useState<File | null>(null);
  const [imageFile, setImageFile] = useState<File | null>(null);
  const [styleFile, setStyleFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  function set<K extends keyof InitForm>(key: K, value: InitForm[K]) {
    setForm({ ...form, [key]: value });
  }

  async function submit(e: Event) {
    e.preventDefault();
    setError("");
    setMessage("");
    // validate locally BEFORE any upload: an empty season would upload into
    // the wrong directory and still fail the init call
    const acc = form.account.trim();
    const sea = form.season.trim();
    if (!/^[a-z0-9_-]+$/.test(acc)) {
      setError("account must be lowercase letters/digits/-/_ only (e.g. bryce-vine)");
      return;
    }
    if (!/^[a-z0-9_-]+$/.test(sea)) {
      setError("season must be lowercase letters/digits/-/_ only (e.g. s01, full)");
      return;
    }
    if (!form.audio.trim() && !audioFile) {
      setError("song audio is required");
      return;
    }
    if (!form.image.trim() && !imageFile) {
      setError("character image is required");
      return;
    }
    const episodesTrimmed = form.episodes.trim().toLowerCase();
    let episodes: number | "auto";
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
    setBusy(true);
    try {
      // upload picks go to the season dirs first; init consumes the paths
      let audio = form.audio;
      let image = form.image;
      let style = form.style_image;
      if (audioFile) {
        setMessage("uploading audio…");
        audio = await api.uploadFile(acc, sea, "audio", audioFile);
      }
      if (imageFile) {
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
        audio,
        image,
        style_image: style,
        episodes,
        episode_duration: duration,
        provider: form.provider,
        provider_model: form.provider_model,
        resolution: form.resolution,
        aspect_ratio: form.aspect_ratio,
        prompt_hints: form.prompt_hints,
        system_instructions: form.system_instructions,
        prompt_instructions: form.prompt_instructions,
        character_name: form.character_name,
        text_share_min: Math.min(form.text_share_min, form.text_share_max),
        text_share_max: Math.max(form.text_share_min, form.text_share_max),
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
              class="subtle small ico-btn"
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
          <div class="field-row">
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
              <FileField label="character image *" icon={Ico.image} file={imageFile} onPick={setImageFile} />
              <TextField
                label="character image path"
                placeholder="/path/to/char.jpg"
                value={form.image}
                onInput={(v) => set("image", v)}
              />
            </div>
          </div>
        </FormSection>
        <FormSection
          title="season"
          icon={<Icon glyph={Ico.music} />}
          collapsed={!!collapsed.season}
          onToggle={() => toggle("season")}
        >
          <div class="field-row">
            <div>
              <TextField
                label="season id"
                placeholder="s01"
                value={form.season}
                onInput={(v) => set("season", v)}
              />
              <p class="hint">any lowercase name (s01, full)</p>
            </div>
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
        <FormSection
          title="story"
          icon={<Icon glyph={Ico.robot} />}
          collapsed={!!collapsed.story}
          onToggle={() => toggle("story")}
        >
          <TextField
              label="character name (optional)"
              placeholder={'e.g. Rin "Sparrow" Kazama'}
              value={form.character_name}
              onInput={(v) => set("character_name", v)}
            />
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
          <div class="tweak-row">
            <b>text frequency</b>
            <RangeField
              label="min"
              min={0}
              max={100}
              value={String(form.text_share_min)}
              title="lower bound of the percent of lyric cues that may become on-screen text"
              onInput={(v) => set("text_share_min", clampTweak(v, 100))}
            />
            <RangeField
              label="max"
              min={0}
              max={100}
              value={String(form.text_share_max)}
              title="upper bound of the percent of lyric cues that may become on-screen text"
              onInput={(v) => set("text_share_max", clampTweak(v, 100))}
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
        </FormSection>
        <FormSection
          title="provider"
          icon={<Icon glyph={Ico.video} />}
          collapsed={!!collapsed.provider}
          onToggle={() => toggle("provider")}
        >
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
  audio: string;
  image: string;
  style_image: string;
  episodes: string;
  episode_duration: string;
  provider: string;
  provider_model: string;
  resolution: string;
  aspect_ratio: string;
  prompt_hints: string;
  system_instructions: string;
  prompt_instructions: string;
  character_name: string;
  text_share_min: number;
  text_share_max: number;
  character_min: number;
  character_max: number;
  cuts_min: number;
  cuts_max: number;
}

function defaultForm(): InitForm {
  return {
    account: "",
    season: "s01",
    audio: "",
    image: "",
    style_image: "",
    episodes: "8",
    episode_duration: "15",
    provider: "pixverse",
    provider_model: "v7",
    resolution: "1080p",
    aspect_ratio: "9:16",
    prompt_hints: "",
    system_instructions: "",
    prompt_instructions: "",
    character_name: "",
    text_share_min: 40,
    text_share_max: 80,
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