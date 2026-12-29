/**
 * Validated online provider models: the dropdown catalog behind the "validated"
 * provider input mode of the new-project form. Mirrors the caps tables in
 * `client/cli/vidlab.py` and `client/cli/kie.py` (MODELS.md); the app validates
 * every submit against them, so a season created here can never carry a
 * provider/model/resolution/aspect combination the provider refuses.
 */

export interface ModelCaps {
  /** identifier sent as the season `provider_model` */
  model: string;
  /** output presets the model accepts (sent as the season `resolution`) */
  resolutions: string[];
  /** `aspect_ratio` values the model accepts */
  aspectRatios: string[];
}

export interface ProviderCatalog {
  provider: string;
  models: ModelCaps[];
}

export const PROVIDER_CATALOG: ProviderCatalog[] = [
  {
    provider: "pixverse",
    models: [
      {
        model: "v7",
        resolutions: ["480p", "720p", "1080p", "2k"],
        aspectRatios: ["auto", "16:9", "4:3", "3:2", "21:9", "1:1", "9:16", "3:4", "2:3"],
      },
    ],
  },
  {
    provider: "vidlab",
    models: [
      {
        model: "magi-2",
        resolutions: ["1080p"],
        aspectRatios: ["21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
      },
      {
        model: "muse-video-2",
        resolutions: ["720p"],
        aspectRatios: ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
      },
      {
        model: "muse-video-2-enhanced",
        resolutions: ["1080p"],
        aspectRatios: ["16:9", "9:16", "1:1", "4:3", "3:4"],
      },
      {
        model: "pixverse-v7",
        resolutions: ["480p", "720p", "1080p", "2k"],
        aspectRatios: ["auto", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16", "3:2", "2:3"],
      },
      {
        model: "seedance-2.6",
        resolutions: ["720p", "1080p", "4k"],
        aspectRatios: ["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
      },
      {
        model: "seedance-2.6-flash",
        resolutions: ["720p", "1080p"],
        aspectRatios: ["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
      },
      {
        model: "wan-4-preview",
        resolutions: ["480p", "720p", "1080p"],
        aspectRatios: ["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
      },
      {
        model: "wan-4-prime",
        resolutions: ["480p", "720p", "1080p"],
        aspectRatios: ["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
      },
      {
        model: "kling-4.0",
        resolutions: ["720p", "1080p"],
        aspectRatios: ["16:9", "9:16", "1:1"],
      },
    ],
  },
  {
    provider: "kie",
    models: [
      {
        model: "magi-2/reference-to-video",
        resolutions: ["1080p"],
        aspectRatios: ["21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
      },
      {
        model: "muse/video-2-0",
        resolutions: ["720p"],
        aspectRatios: ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "auto"],
      },
      {
        model: "pixverse-v7/reference-to-video",
        resolutions: ["480p", "720p", "1080p", "2k"],
        aspectRatios: ["auto", "16:9", "4:3", "3:2", "21:9", "1:1", "9:16", "3:4", "2:3"],
      },
      {
        model: "kling-4.0/reference-to-video",
        resolutions: ["720p", "1080p", "4k"],
        aspectRatios: ["21:9", "16:9", "4:3", "1:1", "3:4", "9:16", "auto"],
      },
      {
        model: "happywan/video",
        resolutions: ["480P", "720P", "1080P"],
        aspectRatios: ["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
      },
      {
        model: "happywan/video-prime",
        resolutions: ["480P", "720P", "1080P", "4K"],
        aspectRatios: ["adaptive", "UHD", "DCI", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
      },
    ],
  },
];

/** The catalog entry for a provider, or undefined for unvalidated providers. */
export function findProvider(provider: string): ProviderCatalog | undefined {
  return PROVIDER_CATALOG.find((entry) => entry.provider === provider);
}

/** The validated model entry for a provider/model pair, or undefined. */
export function findModel(provider: string, model: string): ModelCaps | undefined {
  return findProvider(provider)?.models.find((entry) => entry.model === model);
}

/** Snap a resolution/aspect pair to what the given model accepts (first
 *  option kept when the current value does not apply). Returns the original
 *  values for models absent from the catalog. */
export function snapMedia(
  provider: string,
  model: string,
  resolution: string,
  aspectRatio: string,
): { resolution: string; aspectRatio: string } {
  const caps = findModel(provider, model);
  if (caps === undefined) {
    return { resolution, aspectRatio };
  }
  return {
    resolution: caps.resolutions.includes(resolution) ? resolution : caps.resolutions[0],
    aspectRatio: caps.aspectRatios.includes(aspectRatio) ? aspectRatio : caps.aspectRatios[0],
  };
}

/** Snap a full provider selection to validated values: unknown provider/model
 *  fall back to the catalog default (first provider, its first model), media
 *  snaps to what the resolved model accepts. */
export function snapSelection(
  provider: string,
  model: string,
  resolution: string,
  aspectRatio: string,
): { provider: string; model: string; resolution: string; aspectRatio: string } {
  const entry = findProvider(provider) ?? PROVIDER_CATALOG[0];
  const caps = entry.models.find((item) => item.model === model) ?? entry.models[0];
  return {
    provider: entry.provider,
    model: caps.model,
    ...snapMedia(entry.provider, caps.model, resolution, aspectRatio),
  };
}