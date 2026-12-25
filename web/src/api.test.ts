import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, API_PREFIX, api, isTerminal, pollRun, setApiKey } from "./api";

function mockFetch(body: unknown, status = 200): void {
  const headers = new Map([["content-type", "application/json"]]);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: status >= 200 && status < 300,
      status,
      statusText: status === 200 ? "OK" : "Error",
      headers: { get: (key: string) => headers.get(key.toLowerCase()) ?? null },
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

  it("falls back to the status when the error body is not JSON", async () => {
    // an HTTP/2 gateway error with an HTML body and empty statusText must
    // still produce a usable message (the old fallback rendered as "")
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 502,
        statusText: "",
        headers: { get: () => "text/html" },
        json: async () => {
          throw new SyntaxError("Unexpected token <");
        },
        text: async () => "<html>bad gateway</html>",
      }))
    );
    await expect(api.health()).rejects.toMatchObject({ status: 502, message: "HTTP 502" });
  });

  it("request treats only string bodies as JSON", async () => {
    mockFetch({ uploads: [{ field: "audio", path: "p" }] });
    setApiKey("secret");
    await api.uploadFile("a", "s01", "audio", new File(["x"], "x.mp3"));
    const [, init] = vi.mocked(fetch).mock.calls[0] ?? [];
    const headers = (init as RequestInit | undefined)?.headers as Record<string, string>;
    // a multipart body must keep its own content-type (the boundary)
    expect(headers["content-type"]).toBeUndefined();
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
          headers: { get: () => "application/json" },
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
          headers: { get: () => "application/json" },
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

  it("fetches a run log tail", async () => {
    mockFetch({ id: "r1", status: "succeeded", truncated: false, text: "log line" });
    const log = await api.runLog("r1");
    expect(log.text).toBe("log line");
    const fetchMock = vi.mocked(fetch);
    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${API_PREFIX}/runs/r1/log`);
  });

  it("fetches the dashboard summary", async () => {
    mockFetch([{ account: "a", seasons: 1, episodes_total: 8, videos_done: 2, failed_runs: 0 }]);
    const rows = await api.dashboard();
    expect(rows[0]?.videos_done).toBe(2);
  });

  it("posts a season copy request", async () => {
    mockFetch({ message: "copied" });
    const res = await api.copySeason("a", "s01", { target: "s02", copy_video: true });
    expect(res.message).toBe("copied");
    const [, init] = vi.mocked(fetch).mock.calls[0] ?? [];
    expect((init as RequestInit | undefined)?.method).toBe("POST");
    expect((init as RequestInit | undefined)?.body).toContain('"target":"s02"');
  });

  it("builds the export download url", () => {
    expect(api.exportUrl("a", "s01")).toBe(`${API_PREFIX}/projects/a/seasons/s01/export`);
  });
});