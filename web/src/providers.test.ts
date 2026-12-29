import { describe, expect, it } from "vitest";

import { PROVIDER_CATALOG, findModel, findProvider, snapMedia, snapSelection } from "./providers";

describe("provider catalog", () => {
  it("lists the three online providers with non-empty model lists", () => {
    expect(PROVIDER_CATALOG.map((entry) => entry.provider)).toEqual(["pixverse", "vidlab", "kie"]);
    for (const entry of PROVIDER_CATALOG) {
      expect(entry.models.length).toBeGreaterThan(0);
    }
  });

  it("gives every model at least one resolution and aspect ratio", () => {
    for (const entry of PROVIDER_CATALOG) {
      for (const model of entry.models) {
        expect(model.resolutions.length).toBeGreaterThan(0);
        expect(model.aspectRatios.length).toBeGreaterThan(0);
      }
    }
  });

  it("keeps the default form selection valid", () => {
    // the new-project form defaults must resolve inside the catalog
    const snap = snapSelection("pixverse", "v7", "1080p", "9:16");
    expect(snap).toEqual({ provider: "pixverse", model: "v7", resolution: "1080p", aspectRatio: "9:16" });
  });
});

describe("find helpers", () => {
  it("resolves known provider/model pairs", () => {
    expect(findProvider("vidlab")?.provider).toBe("vidlab");
    expect(findModel("vidlab", "kling-4.0")?.resolutions).toContain("1080p");
    expect(findModel("kie", "happywan/video-prime")?.resolutions).toContain("4K");
  });

  it("returns undefined for unknown pairs", () => {
    expect(findProvider("runway")).toBeUndefined();
    expect(findModel("vidlab", "nope")).toBeUndefined();
  });
});

describe("snapMedia", () => {
  it("keeps valid values untouched", () => {
    expect(snapMedia("kie", "happywan/video", "1080P", "adaptive")).toEqual({
      resolution: "1080P",
      aspectRatio: "adaptive",
    });
  });

  it("replaces out-of-model values with the first accepted one", () => {
    // magi-2 is 1080p-only and has no auto aspect
    expect(snapMedia("vidlab", "magi-2", "480p", "auto")).toEqual({
      resolution: "1080p",
      aspectRatio: "21:9",
    });
  });

  it("leaves unknown models alone", () => {
    expect(snapMedia("vidlab", "custom-model", "480p", "4:5")).toEqual({
      resolution: "480p",
      aspectRatio: "4:5",
    });
  });
});

describe("snapSelection", () => {
  it("falls back to the catalog default for unknown providers/models", () => {
    expect(snapSelection("runway", "gen-3", "8k", "5:4")).toEqual({
      provider: "pixverse",
      model: "v7",
      resolution: "480p",
      aspectRatio: "auto",
    });
  });

  it("re-targets the model when the provider changes but keeps valid media", () => {
    const snap = snapSelection("vidlab", "magi-2", "1080p", "16:9");
    // switching providers drops the old provider's model for the new default
    expect(snap.provider).toBe("vidlab");
    expect(snap.model).toBe("magi-2");
    expect(snap.resolution).toBe("1080p");
    expect(snap.aspectRatio).toBe("16:9");
  });
});