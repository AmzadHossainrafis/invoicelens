"use client";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, ApiError, Me, toLogin } from "@/lib/api";

/** Pages that show a workspace's data: signed-out visitors go to the sign-in page instead. */
const PRIVATE = ["/documents", "/invoices", "/search", "/workspace"];

interface SessionState {
  /** undefined while loading; null when signed out */
  me: Me | null | undefined;
  reload: () => Promise<void>;
  signOut: () => Promise<void>;
  switchWorkspace: (id: string) => Promise<void>;
}

const SessionContext = createContext<SessionState>({
  me: undefined,
  reload: async () => {},
  signOut: async () => {},
  switchWorkspace: async () => {},
});

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const path = usePathname();
  const isPrivate = PRIVATE.some((p) => path === p || path.startsWith(`${p}/`));

  const reload = useCallback(async () => {
    try {
      const m = await api<Me | { user: null }>("/auth/me", { noRedirect: true });
      setMe(m.user ? (m as Me) : null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setMe(null);
      else setMe((m) => m ?? null);
    }
  }, []);

  useEffect(() => { reload(); }, [reload]);
  useEffect(() => { if (isPrivate && me === null) toLogin(); }, [isPrivate, me]);

  const signOut = useCallback(async () => {
    try {
      await api("/auth/logout", { method: "POST" });
    } finally {
      window.location.assign("/");
    }
  }, []);

  const switchWorkspace = useCallback(async (id: string) => {
    await api("/auth/workspace", {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ workspace_id: id }),
    });
    // every page's data belongs to the workspace: start again from the documents list
    window.location.assign("/documents");
  }, []);

  return (
    <SessionContext.Provider value={{ me, reload, signOut, switchWorkspace }}>
      {/* a private page renders (and fetches its data) only once we know who is signed in */}
      {isPrivate && !me ? null : children}
    </SessionContext.Provider>
  );
}

export const useSession = () => useContext(SessionContext);
