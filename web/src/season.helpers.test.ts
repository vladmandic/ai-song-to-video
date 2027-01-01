import { afterEach, describe, expect, it, vi } from "vitest";

import type { EpisodeStatus, SeasonStatus, Workflow } from "./api";

// season.tsx pulls in store.ts, whose module scope touches window/location;
// stub the browser globals BEFORE importing the module under test
vi.stubGlobal("window", { addEventListener: () => undefined, removeEventListener: () => undefined });
vi.stubGlobal("location", { hash: "" });
vi.stubGlobal("history", { replaceState: () => undefined });

const { stepDone, stagesFor, parsePromptSegments, formatTimecode } = await import("./views/season");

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
    mode: "audio",
    story_total_duration: 0,
    episode_duration: 0,
    episode_count: 0,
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
    // the character bible is the required artifact: a style-only analysis is
    // NOT done (the image workflow still owes the character pass)
    expect(stepDone(status({ image_analysis: { style: true } }), "image")).toBe(false);
  });

  it("init is done for a story season only when the derived timeline is complete", () => {
    const story = { mode: "story", story_total_duration: 100, episode_duration: 15 };
    // ceil(100 / 15) = 7 episodes
    expect(stepDone(status(story), "init")).toBe(false);
    expect(
      stepDone(
        status({
          ...story,
          episodes: Array.from({ length: 7 }, (_, i) => episode(`e${String(i + 1).padStart(2, "0")}`, null)),
        }),
        "init"
      )
    ).toBe(true);
    // audio seasons never carry the init step, so it is never "done" there
    expect(stepDone(status(), "init")).toBe(false);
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

  it("finalize counts a no-compress (skipped) delivery as done", () => {
    // finalize with the compress checkbox off re-muxes and delivers without
    // encoding: compress "skipped" + the on-disk file is a completed step
    const file = "s01-e01.mp4";
    const s = {
      ...status({ episodes: [episode("e01", { status: "completed", compress: "skipped", file })] }),
      videos: [{ name: file, size: 1, state: "done" }],
    };
    expect(stepDone(s, "finalize")).toBe(true);
    // a pending compress with the file delivered from raw is NOT finalized
    const pending = {
      ...status({ episodes: [episode("e01", { status: "completed", compress: "pending", file })] }),
      videos: [{ name: file, size: 1, state: "done" }],
    };
    expect(stepDone(pending, "finalize")).toBe(false);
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

  it("shows the local cue cleanup before the prompts llm stage", () => {
    expect(stagesFor(status(), "prompts" as Workflow)).toEqual([
      { kind: "local", label: "cue cleanup" },
      { kind: "llm", label: "episode prompts" },
      { kind: "local", label: "plan validate" },
    ]);
  });
});

describe("parsePromptSegments", () => {
  it("splits timecoded paragraphs into cuts", () => {
    const body = [
      "[000000.00-000002.40] first cut text",
      "[000002.40-000006.60] second cut text",
    ].join("\n");
    expect(parsePromptSegments(body)).toEqual({
      head: [],
      cuts: [
        { start: 0, end: 2.4, text: "first cut text" },
        { start: 2.4, end: 6.6, text: "second cut text" },
      ],
      notes: [],
    });
  });

  it("keeps non-timecoded paragraphs as head/notes", () => {
    const body = [
      "intro paragraph",
      "[000000.00-000002.40] a cut",
      "",
      "Lyric cues (clip-relative timecodes):",
      "  (000000.00) my",
    ].join("\n");
    const parsed = parsePromptSegments(body);
    expect(parsed?.head).toEqual(["intro paragraph"]);
    expect(parsed?.cuts).toHaveLength(1);
    expect(parsed?.notes.join("\n")).toContain("Lyric cues");
  });

  it("returns null for bodies without any timecode marker", () => {
    expect(parsePromptSegments("just prose\n\nmore prose")).toBeNull();
    expect(parsePromptSegments("")).toBeNull();
  });
});

describe("formatTimecode", () => {
  it("renders clip-relative seconds as m:ss.cc", () => {
    expect(formatTimecode(0)).toBe("0:00.00");
    expect(formatTimecode(2.4)).toBe("0:02.40");
    expect(formatTimecode(137.69)).toBe("2:17.69");
    expect(formatTimecode(3600)).toBe("60:00.00");
    expect(formatTimecode(-3)).toBe("0:00.00");
  });
});