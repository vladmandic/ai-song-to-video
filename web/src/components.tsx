import type { ComponentChildren, JSX } from "preact";

import type { RunState } from "./api";

export function Card(props: { title?: string; children: ComponentChildren }) {
  return (
    <section class="card">
      {props.title ? <h3>{props.title}</h3> : null}
      {props.children}
    </section>
  );
}

export function Badge(props: { state: string; ok?: boolean }) {
  const cls = props.ok ? (props.state === "ok" ? "ok" : "dim") : stateClass(props.state);
  return <span class={`badge ${cls}`}>{props.state}</span>;
}

function stateClass(state: string): string {
  switch (state) {
    case "succeeded":
    case "ok":
      return "ok";
    case "failed":
    case "lost":
    case "bad":
      return "bad";
    case "running":
    case "queued":
      return "warn";
    default:
      return "dim";
  }
}

export function runBadge(state: RunState) {
  return <Badge state={state} ok={undefined} />;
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
  type?: string;
}) {
  return (
    <Field label={props.label}>
      <input
        type={props.type ?? "text"}
        value={props.value}
        placeholder={props.placeholder}
        onInput={(e) => props.onInput((e.target as HTMLInputElement).value)}
      />
    </Field>
  );
}

export function CheckField(props: {
  label: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label class="checkbox">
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