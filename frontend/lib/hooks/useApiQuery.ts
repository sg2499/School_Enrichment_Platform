"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeApiError, sharedGet } from "@/lib/api";
import type { DescribedError } from "@/lib/errors";

export type ApiQueryParams = Record<string, string | number | null | undefined>;

export interface ApiQueryOptions {
  /**
   * What is being loaded, as the words that complete "We couldn't ...":
   * "load your tracker summary", "open this attempt". Required, so that no
   * list in the product can fail with a message that doesn't say what
   * failed (lib/errors.ts).
   */
  action: string;
  /** Pass false to hold off (e.g. until the session check is done). */
  enabled?: boolean;
  /**
   * Share the request with an identical read already on its way (Phase 5
   * Batch 2, lib/sharedRequests.ts): for a page whose tabs load the same
   * list at the same moment. Off unless asked for.
   */
  shared?: boolean;
}

/**
 * GET `path` with `params`, re-fetching whenever either changes. Used by the
 * Practice Tracker's server-paginated lists.
 *
 * Keeps the previous response on screen while the next one loads
 * (`loading` is true, `data` is the old page), so paging or filtering a
 * table never flashes it empty -- it dims instead. A response that arrives
 * after a newer request was made is dropped, so a slow page 2 can never
 * overwrite page 3.
 *
 * null/undefined/"" params are left out of the query string entirely.
 *
 * On failure `error` is the sentence to show and `problem` is the same
 * failure in full -- `problem.retryable` says whether offering `reload` as a
 * "Try Again" would be honest.
 */
export function useApiQuery<T>(path: string | null, params: ApiQueryParams, options: ApiQueryOptions) {
  const { action, enabled = true, shared = false } = options;
  const [data, setData] = useState<T | null>(null);
  const [problem, setProblem] = useState<DescribedError | null>(null);
  const [loading, setLoading] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);
  const requestId = useRef(0);

  const cleanParams: Record<string, string | number> = {};
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") cleanParams[key] = value;
  }
  const paramsKey = JSON.stringify(cleanParams);

  useEffect(() => {
    if (!enabled || !path) return;
    const id = ++requestId.current;
    setLoading(true);
    setProblem(null);
    const config = { params: JSON.parse(paramsKey) };
    (shared ? sharedGet<T>(path, config) : api.get<T>(path, config))
      .then(({ data: body }) => {
        if (id === requestId.current) setData(body);
      })
      .catch((err) => {
        if (id === requestId.current) setProblem(describeApiError(err, action));
      })
      .finally(() => {
        if (id === requestId.current) setLoading(false);
      });
  }, [path, paramsKey, enabled, reloadToken, action, shared]);

  const reload = useCallback(() => setReloadToken((n) => n + 1), []);

  return { data, error: problem ? problem.message : null, problem, loading, reload, setData };
}
