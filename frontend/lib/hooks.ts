"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";

/**
 * Fetch JSON from the API; optionally re-poll every `intervalMs` while `poll(data)` is true.
 * Polling pauses while the browser tab is hidden.
 */
export function useApi<T>(path: string | null, opts?: { intervalMs?: number; poll?: (d: T) => boolean }) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [nonce, setNonce] = useState(0);
  const optsRef = useRef(opts);
  optsRef.current = opts;

  const load = useCallback(async () => {
    if (!path) return;
    try {
      const d = await api<T>(path);
      setData(d);
      setError(null);
      return d;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [path]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let cancelled = false;
    let first = true;
    const tick = async () => {
      const d = document.hidden && !first ? undefined : await load();
      first = false;
      const o = optsRef.current;
      if (cancelled || !o?.intervalMs) return;
      if (d === undefined || !o.poll || o.poll(d)) timer = setTimeout(tick, o.intervalMs);
    };
    setLoading(true);
    tick();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [load, nonce]);

  /** reload now and start polling again (e.g. after triggering reprocessing) */
  const restart = useCallback(() => setNonce((n) => n + 1), []);

  return { data, error, loading, reload: load, restart, setData };
}
