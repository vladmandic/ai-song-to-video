import { useEffect, useState } from "preact/hooks";

import { apiKeySignal, api, setApiKey, type Settings } from "../api";
import { Badge, Card, ErrorText, Icon, TextField } from "../components";
import { Ico } from "../icons";

const TOKEN_KEY = "socials_api_key";

export function SettingsView(props: { onTokenChange?: () => void } = {}) {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [asrDevice, setAsrDevice] = useState("");
  const [ffmpegPath, setFfmpegPath] = useState("");
  const [token, setToken] = useState(() => localStorage.getItem(TOKEN_KEY) ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [testing, setTesting] = useState(false);
  const [llmOk, setLlmOk] = useState<boolean | null>(null);

  function saveToken(value: string) {
    const v = value.trim();
    if (v) localStorage.setItem(TOKEN_KEY, v);
    else localStorage.removeItem(TOKEN_KEY);
    setToken(v);
    setApiKey(v);
    props.onTokenChange?.();
  }

  const apiKey = apiKeySignal.value;

  // re-fetch whenever the bearer key changes: a 401 on the initial load
  // recovers once a valid key is entered, without a page reload
  useEffect(() => {
    api
      .getSettings()
      .then((s) => {
        setSettings(s);
        setModel(s.model);
        setBaseUrl(s.base_url);
        setAsrDevice(s.asr_device ?? "");
        setFfmpegPath(s.ffmpeg_path ?? "");
      })
      .catch((err: Error) => setError(err.message));
  }, [apiKey]);

  async function save(e: Event) {
    e.preventDefault();
    // with no settings loaded yet the form fields are empty; saving would
    // wipe the server-side config with blanks
    if (!settings) {
      setError("settings are not loaded yet — wait for the load (or fix the api key)");
      return;
    }
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const res = await api.putSettings({
        model,
        base_url: baseUrl,
        asr_device: asrDevice,
        ffmpeg_path: ffmpegPath,
      });
      saveToken(token);
      setMessage(res.message);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function testConnection() {
    setTesting(true);
    setLlmOk(null);
    try {
      const health = await api.health();
      setLlmOk(health.llm_reachable);
    } catch {
      setLlmOk(false);
    } finally {
      setTesting(false);
    }
  }

  if (!settings && !error) return <p class="muted">loading settings…</p>;

  return (
    <Card title="llm settings" icon={<Icon glyph={Ico.robot} />}>
      <form onSubmit={save}>
        <TextField label="model" value={model} onInput={setModel} />
        <TextField label="base url" value={baseUrl} onInput={setBaseUrl} />
        <TextField
          label="asr device"
          placeholder="empty = auto (cuda, else cpu)"
          value={asrDevice}
          onInput={setAsrDevice}
        />
        <TextField
          label="ffmpeg path"
          placeholder="empty = PATH (e.g. /usr/local/bin/ffmpeg)"
          value={ffmpegPath}
          onInput={setFfmpegPath}
          title="path to the ffmpeg binary (ffprobe is taken from the same directory); empty resolves both from PATH. SOCIALS_FFMPEG_PATH env var still wins at read time."
        />
        <TextField
          label="api key"
          type="password"
          placeholder="bearer token for the server (empty = no auth)"
          value={token}
          onInput={setToken}
          onBlur={saveToken}
          title="sent as Authorization: Bearer <key> when SOCIALS_API_KEY is set; saved in this browser only"
        />
        <p class="muted">
          Stored in project config.json. Environment overrides
          (SOCIALS_LLM_MODEL / SOCIALS_LLM_BASE_URL) still win at read time.
          {settings ? ` Key source: ${settings.api_key_env} env var.` : ""} The api key is
          server bearer auth (SOCIALS_API_KEY), kept in this browser's local storage only.
        </p>
        <div class="row">
          <button class="accent ico-btn" type="submit" disabled={busy || settings === null}>
            <Icon glyph={Ico.check} />
            {busy ? "saving…" : "save"}
          </button>
          <button class="ico-btn" type="button" onClick={testConnection} disabled={testing}>
            <Icon glyph={Ico.network} />
            {testing ? "testing…" : "test connection"}
          </button>
          {llmOk !== null ? <Badge state={llmOk ? "llm online" : "llm offline"} ok={llmOk} /> : null}
        </div>
        <ErrorText error={error} />
        {message ? <p class="muted">{message}</p> : null}
      </form>
    </Card>
  );
}