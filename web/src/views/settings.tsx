import { useEffect, useState } from "preact/hooks";

import { apiKeySignal, api, type Settings } from "../api";
import {
  Badge,
  Card,
  CheckField,
  ErrorText,
  Field,
  Icon,
  RangeField,
  TextField,
} from "../components";
import { Ico } from "../icons";
import { readUiWidth, setUiWidth } from "../ui-width";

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

export function SettingsView() {
  // reading the signal in render subscribes this component: fixing the API
  // key after a 401 re-fetches the settings in place (projects view contract)
  const apiKey = apiKeySignal.value;
  const [settings, setSettings] = useState<Settings | null>(null);
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [llmKey, setLlmKey] = useState("");
  const [device, setDevice] = useState("");
  const [ffmpegPath, setFfmpegPath] = useState("");
  const [codec, setCodec] = useState("av1");
  const [hw, setHw] = useState(true);
  const [quality, setQuality] = useState(5);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [testing, setTesting] = useState(false);
  const [llmOk, setLlmOk] = useState<boolean | null>(null);
  // ui preferences are browser-local (localStorage), not project settings:
  // they take effect immediately and do not go through the save button
  const [uiWidth, setUiWidthValue] = useState(readUiWidth);

  function changeUiWidth(value: string) {
    const next = Number(value);
    if (!Number.isFinite(next)) return;
    setUiWidthValue(next);
    setUiWidth(next);
  }

  // also refetch when the bearer token changes: a 401 on first load only
  // recovers in place once the user fixes the key (matches projects view)
  useEffect(() => {
    let cancelled = false;
    // clear the previous failure: a refetch that succeeds must not leave the
    // old error banner rendering next to a working form
    setError("");
    api
      .getSettings()
      .then((s) => {
        if (cancelled) return;
        setSettings(s);
        setModel(s.model);
        setBaseUrl(s.base_url);
        setLlmKey(s.api_key ?? "");
        setDevice(s.device ?? "");
        setFfmpegPath(s.ffmpeg_path ?? "");
        setCodec(s.codec ?? "av1");
        setHw(s.codec_hw ?? true);
        setQuality(s.codec_quality ?? 5);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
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
      // model/base_url have min_length/pattern constraints: sending "" would
      // 422 the whole save, so a blanked field is omitted (partial PUT keeps
      // the stored value) instead of failing the request
      const res = await api.putSettings({
        ...(model.trim() ? { model } : {}),
        ...(baseUrl.trim() ? { base_url: baseUrl } : {}),
        api_key: llmKey,
        device,
        ffmpeg_path: ffmpegPath,
        codec,
        codec_hw: hw,
        codec_quality: quality,
      });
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
      // send the drafted values: /health would answer for the stored config and
      // report on the endpoint that was there before this edit
      const res = await api.testSettings({
        ...(model.trim() ? { model: model.trim() } : {}),
        ...(baseUrl.trim() ? { base_url: baseUrl.trim() } : {}),
        api_key: llmKey,
      });
      setLlmOk(res.llm_reachable);
    } catch {
      setLlmOk(false);
    } finally {
      setTesting(false);
    }
  }

  if (!settings && !error) return <p class="muted">loading settings…</p>;

  return (
    <form class="settings-view" onSubmit={save}>
      <h2 class="view-heading">settings</h2>
      <p class="muted">Stored in project config.json. Environment overrides still win at read time.</p>
      <Card title="llm">
        <TextField label="openai endpoint" value={baseUrl} onInput={setBaseUrl} />
        <TextField
          label="openai api key"
          type="password"
          placeholder={`stored fallback; ${settings?.api_key_env ?? "SOCIALS_LLM_API_KEY"} wins`}
          value={llmKey}
          onInput={setLlmKey}
        />
        <TextField label="model" value={model} onInput={setModel} />
        <div class="row">
          <button class="ico-btn" type="button" onClick={testConnection} disabled={testing}>
            <Icon glyph={Ico.network} />
            {testing ? "testing…" : "test connection"}
          </button>
          {llmOk !== null ? <Badge state={llmOk ? "llm online" : "llm offline"} ok={llmOk} /> : null}
        </div>
      </Card>
      <Card title="compute">
        <TextField label="device" value={device} onInput={setDevice} />
      </Card>
      <Card title="codecs">
        <TextField
          label="ffmpeg path"
          value={ffmpegPath}
          onInput={setFfmpegPath}
          title="path to the ffmpeg binary (ffprobe is taken from the same directory); empty resolves both from PATH"
        />
        <SelectField
          label="codec"
          value={codec}
          options={["av1", "x265", "x264"]}
          onInput={setCodec}
          title="av1 encodes with av1_nvenc or libsvtav1, x265 with hevc_nvenc or libx265, x264 with h264_nvenc or libx264"
        />
        <CheckField label="hardware acceleration" checked={hw} onChange={setHw} />
        <RangeField
          label="quality"
          value={String(quality)}
          min={0}
          max={10}
          onInput={(v) => setQuality(Number(v) || 0)}
        />
      </Card>
      <Card title="ui">
        <RangeField
          label="app width"
          title="width of the app content column"
          value={String(uiWidth)}
          min={30}
          max={100}
          onInput={changeUiWidth}
        />
      </Card>
      <div class="row">
        <button class="ico-btn" type="submit" disabled={busy || settings === null}>
          <Icon glyph={Ico.check} />
          {busy ? "saving…" : "save"}
        </button>
        <ErrorText error={error} />
        {message ? <p class="muted">{message}</p> : null}
      </div>
    </form>
  );
}