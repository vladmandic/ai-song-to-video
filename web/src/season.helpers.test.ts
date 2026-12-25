import { afterEach, describe, expect, it, vi } from "vitest";

import type { EpisodeStatus, SeasonStatus, Workflow } from "./api";

// season.tsx pulls in store.ts, whose module scope touches window/location;
// stub the browser globals BEFORE importing the module under test
vi.stubGlobal("window", { addEventListener: () => undefined, removeEventListener: () => undefined });
vi.stubGlobal("location", { hash: "" });
vi.stubGlobal("history", { replaceState: () => undefined });

const { stepDone, stagesFor } = await import("./views/season");

afterEach(() => vi.unstubAllGlobals());

function episode(id: string, video: Record<string, unknown> | null, dlss = false): EpisodeStatus {
  return { id, start: 0, end: 10, prompt_exists: false, caption_exists: false, dlss_exists: dlss, video };
}

function status(over: Partial<SeasonStatus> = {}): SeasonStatus {
  return {
    account: "acct",
    season: "s01",
    config_exists: true,
    analysis_exists: false,
    madmom_exists: false,
    asr_exists: false,
    episodes: [],
    image_analysis: {},
    images: [],
    captions_exist: false,
    guides_exist: false,
    prompts_exist: false,
    videos: [],
    runs: [],
    dlss_ops: "nsf",
    ...over,
  };
}

describe("stepDone", () => {
  it("tracks each artifact flag", () => {
    expect(stepDone(status({ analysis_exists: true }), "audio")).toBe(true);
    expect(stepDone(status(), "audio")).toBe(false);
    expect(stepDone(status({ guides_exist: true }), "guides")).toBe(true);
    expect(
      stepDone(status({ image_analysis: { character: true } }), "image")
    ).toBe(true);
  });

  it("video needs every episode generated; empty episode list is never done", () => {
    expect(stepDone(status(), "video")).toBe(false);
    expect(
      stepDone(status({ episodes: [episode("e01", { status: "completed" })] }), "video")
    ).toBe(true);
    expect(
      stepDone(
        status({
          episodes: [episode("e01", { status: "completed" }), episode("e02", { status: "failed" })],
        }),
        "video"
      )
    ).toBe(false);
  });

  it("dlss with a chain needs a fresh sidecar per episode", () => {
    const eps = [episode("e01", { status: "completed" })];
    expect(stepDone(status({ episodes: eps }), "dlss")).toBe(false);
    expect(stepDone(status({ episodes: [episode("e01", { status: "completed" }, true)] }), "dlss")).toBe(
      true
    );
  });

  it("dlss with an empty ops chain is done once the videos are generated", () => {
    // an empty dlss_ops disables the step server-side: nothing left to enhance
    expect(
      stepDone(status({ dlss_ops: "", episodes: [episode("e01", { status: "completed" })] }), "dlss")
    ).toBe(true);
    expect(stepDone(status({ dlss_ops: "" }), "dlss")).toBe(false);
  });

  it("finalize needs a compressed, on-disk file per episode", () => {
    const file = "s01-e01.mp4";
    const v = { status: "completed", compress: "done", file };
    const noFiles = status({ episodes: [episode("e01", v)] });
    expect(stepDone(noFiles, "finalize")).toBe(false);
    const withFile = { ...noFiles, videos: [{ name: file, size: 1, state: "done" }] };
    expect(stepDone(withFile, "finalize")).toBe(true);
    // manifest says done but the file is gone: not done
    expect(stepDone(noFiles, "finalize")).toBe(false);
    // compressed but not yet on disk
    expect(
      stepDone(
        status({ episodes: [episode("e01", { status: "completed", compress: "done", file })] }),
        "finalize"
      )
    ).toBe(false);
  });
});

describe("stagesFor", () => {
  it("builds the dlss stage lines in the configured ops order", () => {
    const s = status({ dlss_ops: "sf" });
    expect(stagesFor(s, "dlss").map((st) => st.label)).toEqual(["superres", "frame gen"]);
  });

  it("falls back to the default chain when the field is missing", () => {
    const s = { ...status(), dlss_ops: undefined as unknown as string };
    // the server default is "nsf": neural render, superres, frame gen
    expect(stagesFor(s, "dlss").map((st) => st.label)).toEqual([
      "neural render",
      "superres",
      "frame gen",
    ]);
  });

  it("keeps the static list for other steps", () => {
    expect(stagesFor(status(), "video" as Workflow).map((st) => st.kind)).toEqual(["provider"]);
  });
});