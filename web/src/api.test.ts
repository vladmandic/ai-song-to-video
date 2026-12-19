import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, API_PREFIX, api, isTerminal, pollRun, setApiKey } from "./api";

function mockFetch(body: unknown, status = 200): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: status >= 200 && status < 300,
      status,
      statusText: status === 200 ? "OK" : "Error",
      json: async () => body,
      text: async () => JSON.stringify(body),
    }))
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  setApiKey("");
});

describe("api client", () => {
  it("prefixes requests with /api/v1", async () => {
    mockFetch({ status: "ok", llm_reachable: true });
    const health = await api.health();
    expect(health.status).toBe("ok");
    const fetchMock = vi.mocked(fetch);
    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${API_PREFIX}/health`);
  });

  it("sends bearer token when set", async () => {
    mockFetch([]);
    setApiKey("secret");
    await api.projects();
    const [, init] = vi.mocked(fetch).mock.calls[0] ?? [];
    const headers = (init as RequestInit | undefined)?.headers as Record<string, string>;
    expect(headers["authorization"]).toBe("Bearer secret");
  });

  it("throws ApiError with server detail on failure", async () => {
    mockFetch({ detail: "season busy" }, 409);
    await expect(api.startRun("a", "s01", { workflow: "prompts" })).rejects.toMatchObject({
      status: 409,
      message: "season busy",
    });
  });

  it("classifies terminal run states", () => {
    const base = { id: "x", workflow: "video", account: "a", season: "s01" };
    expect(isTerminal({ ...base, status: "succeeded", started_at: "", finished_at: "", error: "" })).toBe(true);
    expect(isTerminal({ ...base, status: "failed", started_at: "", finished_at: "", error: "" })).toBe(true);
    expect(isTerminal({ ...base, status: "lost", started_at: "", finished_at: "", error: "" })).toBe(true);
    expect(isTerminal({ ...base, status: "running", started_at: "", finished_at: "", error: "" })).toBe(false);
  });

  it("pollRun stops at terminal state", async () => {
    const states = ["running", "succeeded"];
    let i = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        const body = {
          id: "r1",
          workflow: "video",
          account: "a",
          season: "s01",
          status: states[Math.min(i++, states.length - 1)],
          started_at: "",
          finished_at: "",
          error: "",
        };
        return {
          ok: true,
          status: 200,
          statusText: "OK",
          json: async () => body,
          text: async () => "",
        };
      })
    );
    const final = await pollRun("r1", undefined, 1);
    expect(final.status).toBe("succeeded");
  });

  it("is an ApiError instance", () => {
    expect(new ApiError(404, "nope")).toBeInstanceOf(Error);
  });

  it("treats unknown run states as terminal", () => {
    const base = { id: "x", workflow: "video", account: "a", season: "s01" };
    expect(
      isTerminal({ ...base, status: "exploded" as never, started_at: "", finished_at: "", error: "" })
    ).toBe(true);
  });

  it("pollRun tolerates transient errors", async () => {
    const states = [null, "running", "succeeded"];
    let i = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        const next = states[Math.min(i++, states.length - 1)];
        if (next === null) throw new Error("network blip");
        return {
          ok: true,
          status: 200,
          statusText: "OK",
          json: async () => ({
            id: "r1",
            workflow: "video",
            account: "a",
            season: "s01",
            status: next,
            started_at: "",
            finished_at: "",
            error: "",
          }),
          text: async () => "",
        };
      })
    );
    const final = await pollRun("r1", undefined, 1);
    expect(final.status).toBe("succeeded");
  });

  it("extracts FastAPI 422 array details", async () => {
    mockFetch({ detail: [{ msg: "field required", loc: ["body", "season"] }] }, 422);
    await expect(api.initSeason("a", { season: "x01", audio: "a", image: "b" } as never)).rejects.toMatchObject({
      status: 422,
      message: "field required",
    });
  });

  it("lists seasons per account", async () => {
    mockFetch(["s01", "s02"]);
    expect(await api.seasons("testacc")).toEqual(["s01", "s02"]);
  });
});