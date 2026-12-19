import { useCallback, useEffect, useState } from "preact/hooks";

import { apiKeySignal, api, type InitRequest, type Project } from "../api";
import { Card, ErrorText, TextField } from "../components";
import { openSeason } from "../store";

export function ProjectsView() {
  const [accounts, setAccounts] = useState<Project[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [reloadTick, setReloadTick] = useState(0);
  const [accountSeasons, setAccountSeasons] = useState<Record<string, string[]>>({});
  const reload = useCallback(() => setReloadTick((t) => t + 1), []);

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
    // apiKeySignal re-triggers so a corrected key recovers from 401s without reload
  }, [reloadTick, apiKeySignal.value]);

  return (
    <>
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
                <span class="muted">{p.path}</span>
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
      const body: InitRequest = {
        account: form.account,
        season: form.season,
        audio: form.audio,
        image: form.image,
        style_image: form.style_image,
        episodes: Number(form.episodes) || 8,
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
            label="episodes"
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
        <TextField
          label="song audio path (on server)"
          placeholder="/path/to/song.mp3"
          value={form.audio}
          onInput={(v) => set("audio", v)}
        />
        <div class="field-row">
          <TextField
            label="character image path"
            placeholder="/path/to/char.jpg"
            value={form.image}
            onInput={(v) => set("image", v)}
          />
          <TextField
            label="style image path (optional)"
            value={form.style_image}
            onInput={(v) => set("style_image", v)}
          />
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
          <button type="submit" disabled={busy}>
            {busy ? "creating…" : "create season"}
          </button>
        </div>
        <ErrorText error={error} />
        {message ? <p class="muted">{message}</p> : null}
      </form>
    </Card>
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