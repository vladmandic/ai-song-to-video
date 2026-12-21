import { useEffect, useState } from "preact/hooks";

import { api, type Settings } from "../api";
import { Badge, Card, ErrorText, TextField } from "../components";

export function SettingsView() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [asrDevice, setAsrDevice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [testing, setTesting] = useState(false);
  const [llmOk, setLlmOk] = useState<boolean | null>(null);

  useEffect(() => {
    api
      .getSettings()
      .then((s) => {
        setSettings(s);
        setModel(s.model);
        setBaseUrl(s.base_url);
        setAsrDevice(s.asr_device ?? "");
      })
      .catch((err: Error) => setError(err.message));
  }, []);

  async function save(e: Event) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const res = await api.putSettings({ model, base_url: baseUrl, asr_device: asrDevice });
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
    <Card title="llm settings">
      <form onSubmit={save}>
        <TextField label="model" value={model} onInput={setModel} />
        <TextField label="base url" value={baseUrl} onInput={setBaseUrl} />
        <TextField
          label="asr device"
          placeholder="empty = auto (cuda, else cpu)"
          value={asrDevice}
          onInput={setAsrDevice}
        />
        <p class="muted">
          Stored in project config.json. Environment overrides
          (SOCIALS_LLM_MODEL / SOCIALS_LLM_BASE_URL) still win at read time.
          {settings ? ` Key source: ${settings.api_key_env} env var.` : ""}
        </p>
        <div class="row">
          <button class="accent" type="submit" disabled={busy}>
            {busy ? "saving…" : "save"}
          </button>
          <button type="button" onClick={testConnection} disabled={testing}>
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