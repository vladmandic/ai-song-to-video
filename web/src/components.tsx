import { useEffect, useState } from "preact/hooks";

import { api, isTerminal, type RunProgress, type RunStatus } from "./api";
import { Ico } from "./icons";
import type { ComponentChildren, HTMLInputTypeAttribute, JSX } from "preact";

export function SelectField(props: {
  label: string;
  value: string;
  options: string[];
  onInput: (v: string) => void;
  title?: string;
}) {
  return (
    <Field label={props.label}>
      <select value={props.value} title={props.title} onChange={(e) => props.onInput((e.target as HTMLSelectElement).value)}>
        {props.options.map((opt) => (
          <option value={opt}>{opt}</option>
        ))}
      </select>
    </Field>
  );
}

/**Checkpoint and lora filenames inside a tela models folder. Refetches
 *(debounced) whenever the folder path changes; a missing folder or server
 * error leaves the lists empty. */
export function useTelaCatalog(modelsDir: string): { models: string[]; loras: string[] } {
  const [catalog, setCatalog] = useState({ models: [] as string[], loras: [] as string[] });
  useEffect(() => {
    let cancelled = false;
    // drop the previous folder's listings immediately: during the debounce +
    // fetch window the dropdown would otherwise offer checkpoints that do not
    // exist in the folder the user just typed
    setCatalog({ models: [], loras: [] });
    const timer = setTimeout(() => {
      api
        .telaModels(modelsDir)
        .then((data) => {
          if (!cancelled) setCatalog(data ?? { models: [], loras: [] });
        })
        .catch(() => {
          if (!cancelled) setCatalog({ models: [], loras: [] });
        });
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [modelsDir]);
  return catalog;
}

/**Reduced `width:height` ratio label shown next to the tela size sliders
 *(e.g. 1024x768 -> "4:3"). Non-positive/invalid sizes render empty. */
export function aspectLabel(width: string | number, height: string | number): string {
  const w = Math.round(Number(width));
  const h = Math.round(Number(height));
  if (!(w > 0) || !(h > 0)) return "";
  const gcd = (a: number, b: number): number => (b === 0 ? a : gcd(b, a % b));
  const d = gcd(w, h) || 1;
  return `${w / d}:${h / d}`;
}

/**Split a tela lora spec (`file[:strength[:mode]]`) into its filename and
 * the trailing spec, so picking a different file keeps the stored
 * strength/mode suffix. Unparsable values carry no suffix. */
export function splitLoraSpec(spec: string): { name: string; suffix: string } {
  const match = spec.match(/^([^:]*\.safetensors)(?::(.*))?$/);
  if (!match) return { name: spec, suffix: "" };
  return { name: match[1], suffix: match[2] ? `:${match[2]}` : "" };
}

/**Whether a card's collapse preference is stored (best-effort: private-mode
 * and disabled storage simply read as "expanded"). */
function readCollapsed(key: string): boolean {
  try {
    return localStorage.getItem(key) === "1";
  } catch {
    return false;
  }
}

export function Card(props: {
  title?: string;
  /** optional element rendered next to the title (e.g. a cancel action) */
  action?: ComponentChildren;
  /** decorative watermark icon in a muted left-padding zone (needs a title) */
  icon?: ComponentChildren;
  /** extra classes on the card section (e.g. "flush" for edge-to-edge media) */
  class?: string;
  children: ComponentChildren;
}) {
  // collapse state remembered per card title across reloads
  // collapse state remembered per card title across reloads
  const key = `card-collapsed:${props.title ?? "?"}`;
  const [collapsed, setCollapsed] = useState<boolean>(() => readCollapsed(key));
  // the storage key follows the title: re-read it when the title changes, or a
  // card that renames itself keeps showing the previous card's state
  useEffect(() => {
    setCollapsed(readCollapsed(key));
  }, [key]);
  const toggle = () => {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(key, next ? "1" : "0");
      } catch {
        /* storage unavailable: collapse is best-effort */
      }
      return next;
    });
  };
  const hasSpine = Boolean(props.title && props.icon && !props.class?.includes("flush"));

  return (
    <section
      class={`card${props.class ? ` ${props.class}` : ""}${props.icon ? " watermarked" : ""}${hasSpine ? " spined" : ""}${collapsed ? " collapsed" : ""}`}
    >
      {hasSpine ? (
        /* left spine: watermark icon and section title rotated 90° left both
           toggle collapse (same as the chevron); full text stays in a tooltip */
        <div class="card-spine" aria-hidden={undefined}>
          <button
            type="button"
            class="card-watermark card-spine-toggle"
            aria-expanded={!collapsed}
            aria-label={collapsed ? "expand section" : "collapse section"}
            title={collapsed ? "expand" : "collapse"}
            onClick={toggle}
          >
            {props.icon}
          </button>
          <span
            class="card-spine-title"
            title={`${props.title} - click to ${collapsed ? "expand" : "collapse"}`}
            aria-hidden="true"
            onClick={toggle}
          >
            {props.title}
          </span>
          <div class="card-spine-foot">
            {props.action ?? null}
            <button
              type="button"
              class="card-collapse"
              aria-expanded={!collapsed}
              aria-label={collapsed ? "expand section" : "collapse section"}
              title={collapsed ? "expand" : "collapse"}
              onClick={toggle}
            >
              <Icon glyph={collapsed ? Ico.chevronRight : Ico.chevronDown} />
            </button>
          </div>
        </div>
      ) : null}
      {props.icon && !hasSpine && !props.class?.includes("flush") ? (
        <span class="card-watermark" aria-hidden="true">
          {props.icon}
        </span>
      ) : null}
      {props.title && !hasSpine ? (
        <div class="card-head">
          <h3>{props.title}</h3>
          <span class="card-head-actions">
            {props.action ?? null}
            <button
              type="button"
              class="card-collapse"
              aria-expanded={!collapsed}
              aria-label={collapsed ? "expand section" : "collapse section"}
              title={collapsed ? "expand" : "collapse"}
              onClick={toggle}
            >
              <Icon glyph={collapsed ? Ico.chevronRight : Ico.chevronDown} />
            </button>
          </span>
        </div>
      ) : null}
      {!collapsed ? props.children : null}
    </section>
  );
}

export function Badge(props: { state: string; ok?: boolean }) {
  const cls =
    props.ok === undefined ? stateClass(props.state) : props.ok ? "ok" : "bad";
  return <span class={`badge ${cls}`}>{props.state}</span>;
}

function stateClass(state: string): string {
  switch (state) {
    case "succeeded":
    case "ok":
    case "done":
      return "ok";
    case "failed":
    case "lost":
    case "bad":
      return "bad";
    case "running":
    case "queued":
    case "pending":
      return "warn";
    case "manual":
    case "skipped":
      return "warn";
    case "raw":
      // generated provider render, awaiting dlss/finalize: playable, not done
      return "warn";
    default:
      return "dim";
  }
}

/** Inline Nerd Font icon. Decorative by default (aria-hidden); pass a
 *  `label` when the icon is the only content of a control. */
export function Icon(props: { glyph: string; label?: string; title?: string }) {
  return (
    <span
      class="ico"
      aria-hidden={props.label ? undefined : "true"}
      aria-label={props.label}
      title={props.title}
    >
      {props.glyph}
    </span>
  );
}

export function Field(props: { label: string; children: JSX.Element }) {
  return (
    <div class="field">
      <label>{props.label}</label>
      {props.children}
    </div>
  );
}

export function TextField(props: {
  label: string;
  value: string;
  onInput: (v: string) => void;
  placeholder?: string;
  type?: HTMLInputTypeAttribute;
  /** native tooltip content (title attribute) */
  title?: string;
  /** read-only display: the input renders disabled and never calls onInput */
  disabled?: boolean;
  /** fired with the current value when the input loses focus (auto-commit) */
  onBlur?: (v: string) => void;
}) {
  // preact 11 types <input> as a discriminated union keyed on `type`; a
  // dynamic type only satisfies the union when spread through the element's
  // own attribute type.
  const typeProps = { type: props.type ?? "text" } as unknown as JSX.IntrinsicElements["input"];
  return (
    <Field label={props.label}>
      <input
        {...typeProps}
        value={props.value}
        placeholder={props.placeholder}
        title={props.title}
        disabled={props.disabled}
        onInput={(e) => props.onInput((e.target as HTMLInputElement).value)}
        // read the live DOM value, not this render's props.value: a deferred
        // or debounced onInput would otherwise auto-commit the pre-edit value
        onBlur={
          props.onBlur
            ? (e) => props.onBlur?.((e.target as HTMLInputElement).value)
            : undefined
        }
      />
    </Field>
  );
}

export function RangeField(props: {
  label: string;
  value: string;
  onInput: (v: string) => void;
  min?: number;
  max?: number;
  step?: number;
  /** native tooltip content (title attribute) */
  title?: string;
}) {
  // label and slider share a single line; `props.label` renders inline in
  // front of the slider (the value itself is shown by the row's own label)
  return (
    <div class="range-field">
      <label title={props.title}>{props.label}</label>
      <input
        type="range"
        min={props.min ?? 0}
        max={props.max ?? 100}
        step={props.step ?? 1}
        value={props.value}
        title={props.title}
        onInput={(e) => props.onInput((e.target as HTMLInputElement).value)}
      />
    </div>
  );
}

export function TextArea(props: {
  label: string;
  value: string;
  onInput: (v: string) => void;
  placeholder?: string;
  rows?: number;
  /** native tooltip content (title attribute) */
  title?: string;
}) {
  return (
    <Field label={props.label}>
      <textarea
        rows={props.rows ?? 3}
        value={props.value}
        placeholder={props.placeholder}
        title={props.title}
        onInput={(e) => props.onInput((e.target as HTMLTextAreaElement).value)}
      />
    </Field>
  );
}

export function CheckField(props: {
  label: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  /** native tooltip content (title attribute) */
  title?: string;
}) {
  return (
    <label class="checkbox" title={props.title}>
      <input
        type="checkbox"
        checked={props.checked}
        onChange={(e) => props.onChange((e.target as HTMLInputElement).checked)}
      />
      {props.label}
    </label>
  );
}

export function ErrorText(props: { error: string }) {
  return props.error ? <div class="error">{props.error}</div> : null;
}

/** Destructive-action gate: confirm only unlocks when the text matches exactly. */
export function TypedConfirm(props: {
  expected: string;
  placeholder: string;
  onConfirm: (value: string) => void;
  onCancel: () => void;
}) {
  const [value, setValue] = useState("");
  return (
    <div class="row" style={{ marginTop: "8px" }}>
      <input
        style={{ maxWidth: "220px" }}
        placeholder={props.placeholder}
        value={value}
        autoFocus
        onInput={(e) => setValue((e.target as HTMLInputElement).value)}
      />
      <button
        type="button"
        class="danger ico-btn"
        disabled={value !== props.expected}
        onClick={() => props.onConfirm(value)}
      >
        <Icon glyph={Ico.check} />
        confirm
      </button>
      <button class="ico-btn" type="button" onClick={props.onCancel}>
        <Icon glyph={Ico.close} />
        cancel
      </button>
    </div>
  );
}
/* ------------------------------------------------------- run progress bars */

/** Progress bar for the workflow currently running: the server reports the
 *  planned step count and the completed steps (app/progress.py); this renders
 *  it as a deterministic bar with the current step label. */
export function RunProgressBar(props: { progress: RunProgress }) {
  const { done, total, label, detail } = props.progress;
  // `detail` is the intra-step fraction of the current step (tela serve jobs
  // report a live percentage); it smooths the bar between step completions
  const eff = Math.min(total, done + (detail ?? 0));
  const pct = total > 0 ? Math.min(100, Math.round((eff / total) * 100)) : 0;
  return (
    <div class="run-progress">
      <div
        class="run-progress-track"
        role="progressbar"
        aria-valuemin={0}
        aria-valuenow={eff}
        aria-valuemax={total}
      >
        <div class="run-progress-fill" style={{ width: `${pct}%` }} />
      </div>
      <span class="run-progress-label">
        {done}/{total}
        {label ? ` — ${label}` : ""}
      </span>
    </div>
  );
}

/** Row label of a workflow's step progress ("videos", "images", ...): that
 *  row counts finished steps of the whole workflow, while the singular name
 *  below it names the single item being worked on right now. */
const STEP_ROW_LABELS: Record<string, string> = {
  video: "videos",
  image: "images",
  caption: "captions",
};

function stepRowLabel(workflow: string): string {
  return STEP_ROW_LABELS[workflow] ?? workflow;
}

/** Run console progress block: three bars over the same run record -
 *  a "total" bar across the whole run chain (all queued workflows combined),
 *  the running task's step progress ("videos 2/9"), and - when the tool
 *  reports progress INSIDE a step (a local tela render exposes a live
 *  percentage) - the single item's own bar ("video e03 · 41%").
 *  With no chain the single task's progress mirrors onto the total bar; a
 *  task that ended successfully counts as complete. */
export function RunLogProgress(props: { tasks: string[]; completed: number; run: RunStatus | null; busy: boolean }) {
  const prog = props.run?.progress ?? null;
  const succeededEnd = Boolean(props.run && isTerminal(props.run) && props.run.status === "succeeded");
  const taskFrac =
    prog && prog.total > 0
      ? Math.min(1, (prog.done + (prog.detail ?? 0)) / prog.total)
      : succeededEnd
        ? 1
        : 0;
  const overallFrac = props.tasks.length ? Math.min(1, (props.completed + taskFrac) / props.tasks.length) : 0;
  const overallPct = Math.round(overallFrac * 100);
  const taskPct = Math.round(taskFrac * 100);
  const taskName = stepRowLabel(props.run?.workflow || props.tasks[Math.min(props.completed, props.tasks.length - 1)] || "task");
  // the task row only makes sense while something is running or reporting:
  // a finished run with no progress record keeps the total bar only
  const showTask = Boolean(prog) || props.busy;
  // the per-item row exists only when the run reports intra-step progress at
  // all: remote providers hand back a result and no percentage mid-job
  const detailName = props.run?.workflow || "item";
  const detail = prog ? Math.min(1, Math.max(0, prog.detail ?? 0)) : 0;
  const detailPct = Math.round(detail * 100);
  const showDetail = Boolean(prog && prog.step) || detail > 0;
  return (
    <div class="run-progress-block">
      <div class="run-progress">
        <span class="run-progress-name">total</span>
        <div
          class="run-progress-track"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={overallPct}
          aria-label="total run progress"
        >
          <div class="run-progress-fill" style={{ width: `${overallPct}%` }} />
        </div>
        <span class="run-progress-label">{overallPct}%</span>
      </div>
      {showTask ? (
        <div class="run-progress">
          <span class="run-progress-name">{taskName}</span>
          <div
            class="run-progress-track"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={taskPct}
            aria-label={`${taskName} progress`}
          >
            <div class="run-progress-fill" style={{ width: `${taskPct}%` }} />
          </div>
          <span class="run-progress-label">
            {prog ? `${prog.done}/${prog.total}${prog.label ? ` — ${prog.label}` : ""}` : "waiting…"}
          </span>
        </div>
      ) : null}
      {showDetail ? (
        <div class="run-progress">
          <span class="run-progress-name">{detailName}</span>
          <div
            class="run-progress-track"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={detailPct}
            aria-label={`${detailName} progress`}
          >
            <div class="run-progress-fill" style={{ width: `${detailPct}%` }} />
          </div>
          <span class="run-progress-label">
            {prog?.step ? `${prog.step} · ` : ""}
            {detailPct}%
          </span>
        </div>
      ) : null}
    </div>
  );
}
