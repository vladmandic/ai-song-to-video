import { useState } from "preact/hooks";

import type { ComponentChildren, JSX } from "preact";

export function Card(props: {
  title?: string;
  /** optional element rendered next to the title (e.g. a cancel action) */
  action?: ComponentChildren;
  children: ComponentChildren;
}) {
  return (
    <section class="card">
      {props.title ? (
        <div class="card-head">
          <h3>{props.title}</h3>
          {props.action ?? null}
        </div>
      ) : null}
      {props.children}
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
      return "warn";
    case "manual":
    case "skipped":
      return "warn";
    default:
      return "dim";
  }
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
        class="danger"
        disabled={value !== props.expected}
        onClick={() => props.onConfirm(value)}
      >
        confirm
      </button>
      <button type="button" onClick={props.onCancel}>
        cancel
      </button>
    </div>
  );
}