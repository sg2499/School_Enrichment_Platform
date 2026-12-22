/**
 * One request for identical reads made at the same moment (Phase 5 Batch 2,
 * A-046, 14 Dec 2026).
 *
 * Curriculum Studio's page and its tabs each load what they show, so a
 * school admin's page asked for the boards, subjects, board courses and the
 * calendar twice in the same instant, and the Super Admin's asked for the
 * whole chapter list twice (1.3 s and 2.9 s on production), and the profile
 * photo twice. Each of those reads now goes through sharedGet: a read that
 * is still on its way is shared with a second caller asking for exactly the
 * same thing (same address, same parameters, same signed-in role, same kind
 * of answer), and each caller gets its own copy of the answer.
 *
 * Nothing is kept once the answer arrives: the next read asks again. And a
 * read is never shared across a change: every save, delete or other change
 * request moves `generation` on, as it starts and again as it finishes, so a
 * list reloaded after a change is always fetched fresh, never answered from
 * a request that began before the change. A failed read is forgotten too,
 * so Try Again really tries again.
 *
 * Opt-in, by design: only the reads that were measured going out twice use
 * it. Everything else calls `api` as before.
 */

export type SharedGetConfig = {
  params?: Record<string, unknown>;
  headers?: Record<string, unknown>;
  responseType?: string;
};

export type SharedGetDeps<R extends { data: unknown }> = {
  /** The real read (api.get). */
  get: (path: string, config?: SharedGetConfig) => Promise<R>;
  /** Who the request will be answered as when it names no role of its own:
   *  the role, and the person the page was opened for (lib/api.ts). */
  role: () => string | null | undefined;
  /** Moves on at every change request (lib/api.ts). */
  generation: () => number;
};

/** The parameters as the request sends them: axios leaves out undefined and
 * null, so `{}` and `{ board_id: undefined }` are the same read. */
export function paramsKey(params?: Record<string, unknown>): string {
  if (!params) return "";
  const kept = Object.keys(params)
    .filter((key) => params[key] !== undefined && params[key] !== null)
    .sort()
    .map((key) => [key, String(params[key])]);
  return kept.length ? JSON.stringify(kept) : "";
}

function headerRole(headers?: Record<string, unknown>): string | null {
  if (!headers) return null;
  const value = headers["X-Auth-Role"] ?? headers["x-auth-role"];
  return typeof value === "string" ? value : null;
}

/** A private copy of a JSON answer, so one caller changing its copy can't
 * change another's. A Blob (a picture) can't be changed and is shared. */
function copyOf<T>(data: T): T {
  if (data === undefined || data === null) return data;
  if (typeof Blob !== "undefined" && data instanceof Blob) return data;
  if (typeof data !== "object") return data;
  return JSON.parse(JSON.stringify(data)) as T;
}

export function createSharedGet<R extends { data: unknown }>(deps: SharedGetDeps<R>) {
  const inFlight = new Map<string, Promise<R>>();

  function keyFor(path: string, config?: SharedGetConfig): string {
    return JSON.stringify([
      deps.generation(),
      headerRole(config?.headers) ?? deps.role() ?? "",
      path,
      paramsKey(config?.params),
      config?.responseType ?? "json",
    ]);
  }

  function sharedGet(path: string, config?: SharedGetConfig): Promise<R> {
    const key = keyFor(path, config);
    let pending = inFlight.get(key);
    if (!pending) {
      const started = deps.get(path, config);
      pending = started;
      inFlight.set(key, started);
      const forget = () => {
        if (inFlight.get(key) === started) inFlight.delete(key);
      };
      started.then(forget, forget);
    }
    return pending.then((response) => ({ ...response, data: copyOf(response.data) }));
  }

  return { sharedGet, inFlightCount: () => inFlight.size };
}
