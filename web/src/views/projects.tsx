import { useCallback, useEffect, useState } from "preact/hooks";

import { apiKeySignal, api, type AccountSummary, type InitRequest, type Project } from "../api";
import { Badge, Card, ErrorText, TextField, TypedConfirm } from "../components";
import { openSeason } from "../store";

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
      <Hero onCreate={openCreate} />
      {loading ? (
        <Card>
          <p class="muted">loading projects…</p>
        </Card>
      ) : accounts.length === 0 ? null : (
          <div class="accounts-grid">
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
                      <strong>{p.account}</strong>
                      {deleting === p.account ? (
                        <button class="subtle small" onClick={() => setDeleting("")}>
                          cancel
                        </button>
                      ) : (
                        <button
                          class="subtle small danger"
                          onClick={() => setDeleting(p.account)}
                          title={`delete workspace ${p.account}`}
                        >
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
                              class="chip"
                              title={`open season ${p.account}/${season}`}
                              onClick={() => openSeason(p.account, season)}
                            >
                              {season}
                            </button>
                          ))
                        ) : (
                          <span class="muted">no projects yet — create one below</span>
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
      {showCreate || (!loading && accounts.length === 0) ? (
        <CreateProjectCard
          onCreated={reload}
          onClose={accounts.length > 0 ? () => setShowCreate(false) : undefined}
        />
      ) : null}
    </>
  );
}

/** First-run orientation: what the app does, the pipeline, and a CTA. */
function Hero(props: { onCreate: () => void }) {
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
      <div>
        <ol class="hero-steps" aria-label="pipeline steps">
          <li>audio</li>
          <li>asr</li>
          <li>image</li>
          <li>prompts</li>
          <li>caption</li>
          <li>video</li>
        </ol>
        <div class="row" style={{ marginTop: "12px", justifyContent: "flex-end" }}>
          <button class="accent" type="button" onClick={props.onCreate}>
            + new project
          </button>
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
    setBusy(true);
    setError("");
    setMessage("");
    try {
      // upload picks go to the season dirs first; init consumes the paths
      const acc = form.account || "upload";
      const sea = form.season || "s01";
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
        account: form.account,
        season: form.season,
        audio,
        image,
        style_image: style,
        episodes: form.episodes.trim().toLowerCase() === "auto" ? "auto" : Number(form.episodes) || 8,
        episode_duration: Number(form.episode_duration) || 15,
        provider: form.provider,
        provider_model: form.provider_model,
        resolution: form.resolution,
        aspect_ratio: form.aspect_ratio,
        theme: form.theme,
      };
      const res = await api.initSeason(body.account || form.account, body);
      setMessage(res.message);
      props.onCreated();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div id="create-season">
      <Card title="new project" action={props.onClose ? (
        <button class="subtle small" type="button" onClick={props.onClose} title="close">
          cancel
        </button>
      ) : undefined}>
        <form onSubmit={submit}>
          <h3>basics</h3>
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
              <TextField
                label="season id"
                placeholder="s01"
                value={form.season}
                onInput={(v) => set("season", v)}
              />
              <p class="hint">s01&ndash;s99</p>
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
          <h3 class="card-group">media</h3>
          <p class="hint" style={{ marginBottom: "10px" }}>
            Upload a file, or paste a path that already exists on the server.
          </p>
          <div class="field-row">
            <div>
              <FileField label="song audio *" file={audioFile} onPick={setAudioFile} />
              <TextField
                label="song audio path (on server)"
                placeholder="/path/to/song.mp3"
                value={form.audio}
                onInput={(v) => set("audio", v)}
              />
            </div>
            <div>
              <FileField label="character image *" file={imageFile} onPick={setImageFile} />
              <TextField
                label="character image path"
                placeholder="/path/to/char.jpg"
                value={form.image}
                onInput={(v) => set("image", v)}
              />
            </div>
            <div>
              <FileField label="style image (optional)" file={styleFile} onPick={setStyleFile} />
              <TextField
                label="style image path (optional)"
                value={form.style_image}
                onInput={(v) => set("style_image", v)}
              />
            </div>
          </div>
          <details class="advanced">
            <summary>video provider settings</summary>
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
            <TextField label="theme hint (optional)" value={form.theme} onInput={(v) => set("theme", v)} />
          </details>
          <div class="row">
            <button class="accent big" type="submit" disabled={busy}>
              {busy ? "creating…" : "create project"}
            </button>
            <span class="hint">next: open the season and run the pipeline</span>
          </div>
          <ErrorText error={error} />
          {message ? <p class="muted">{message}</p> : null}
        </form>
      </Card>
    </div>
  );
}

function FileField(props: { label: string; file: File | null; onPick: (f: File | null) => void }) {
  return (
    <div class="field">
      <label>{props.label}</label>
      <input
        type="file"
        onChange={(e) => props.onPick((e.target as HTMLInputElement).files?.[0] ?? null)}
      />
      {props.file ? <span class="muted">{props.file.name}</span> : null}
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
  theme: string;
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
    theme: "",
  };
}