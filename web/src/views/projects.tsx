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
  const reload = useCallback(() => setReloadTick((t) => t + 1), []);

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
      {summary.length > 0 ? (
        <Card title="overview">
          <table>
            <thead>
              <tr>
                <th>account</th>
                <th>seasons</th>
                <th>episodes</th>
                <th>videos done</th>
                <th>failed runs</th>
              </tr>
            </thead>
            <tbody>
              {summary.map((row) => (
                <tr key={row.account}>
                  <td>
                    <strong>{row.account}</strong>
                  </td>
                  <td>{row.seasons}</td>
                  <td>{row.episodes_total}</td>
                  <td>
                    {row.videos_done}/{row.episodes_total}
                  </td>
                  <td>
                    {row.failed_runs > 0 ? <Badge state={`${row.failed_runs} failed`} ok={false} /> : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      ) : null}
      <Card title="accounts">
        {loading ? (
          <p class="muted">loading…</p>
        ) : accounts.length === 0 ? (
          <p class="muted">no accounts yet — create a season below.</p>
        ) : (
          <ul>
            {accounts.map((p) => (
              <li key={p.account}>
                <strong>{p.account}</strong>{" "}
                {(accountSeasons[p.account] ?? []).length > 0 ? (
                  (accountSeasons[p.account] ?? []).map((season) => (
                    <button
                      key={season}
                      style={{ marginLeft: "6px" }}
                      onClick={() => openSeason(p.account, season)}
                    >
                      {season}
                    </button>
                  ))
                ) : (
                  <span class="muted" style={{ marginLeft: "6px" }}>
                    no seasons
                  </span>
                )}{" "}
                <button
                  style={{ marginLeft: "6px", padding: "4px 12px" }}
                  class="danger"
                  onClick={() => setDeleting(p.account)}
                >
                  delete
                </button>{" "}
                <span class="muted">{p.path}</span>
                {deleting === p.account ? (
                  <TypedConfirm
                    expected={p.account}
                    placeholder={`type ${p.account}`}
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
                ) : null}
              </li>
            ))}
          </ul>
        )}
        <ErrorText error={error} />
      </Card>
      <CreateProjectCard onCreated={reload} />
    </>
  );
}

export function CreateProjectCard(props: { onCreated: () => void }) {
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
    <Card title="new season">
      <form onSubmit={submit}>
        <div class="field-row">
          <TextField
            label="account"
            placeholder="myacc"
            value={form.account}
            onInput={(v) => set("account", v)}
          />
          <TextField
            label="season id"
            placeholder="s01"
            value={form.season}
            onInput={(v) => set("season", v)}
          />
          <TextField
            label="episodes (n or auto)"
            placeholder="8"
            value={form.episodes}
            onInput={(v) => set("episodes", v)}
          />
          <TextField
            label="episode duration (s)"
            placeholder="15"
            value={form.episode_duration}
            onInput={(v) => set("episode_duration", v)}
          />
        </div>
        <div class="field-row">
          <div>
            <FileField label="song audio (upload)" file={audioFile} onPick={setAudioFile} />
            <TextField
              label="song audio path (on server)"
              placeholder="/path/to/song.mp3"
              value={form.audio}
              onInput={(v) => set("audio", v)}
            />
          </div>
          <div>
            <FileField label="character image (upload)" file={imageFile} onPick={setImageFile} />
            <TextField
              label="character image path"
              placeholder="/path/to/char.jpg"
              value={form.image}
              onInput={(v) => set("image", v)}
            />
          </div>
          <div>
            <FileField label="style image (upload)" file={styleFile} onPick={setStyleFile} />
            <TextField
              label="style image path (optional)"
              value={form.style_image}
              onInput={(v) => set("style_image", v)}
            />
          </div>
        </div>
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
        <div class="row">
          <button class="accent" type="submit" disabled={busy}>
            {busy ? "creating…" : "create season"}
          </button>
        </div>
        <ErrorText error={error} />
        {message ? <p class="muted">{message}</p> : null}
      </form>
    </Card>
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