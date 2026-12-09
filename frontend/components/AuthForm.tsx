"use client";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";

/** A relative path inside this site, or the documents list: never an open redirect. */
/** Where to go after signing in: only a page of this site (`?next=/\\evil.com` resolves elsewhere). */
function safeNext(): string {
  const next = new URLSearchParams(window.location.search).get("next") ?? "";
  try {
    const url = new URL(next, window.location.origin);
    if (next.startsWith("/") && url.origin === window.location.origin
        && !["/login", "/signup"].includes(url.pathname)) {
      return url.pathname + url.search + url.hash;
    }
  } catch {
    // not a URL at all
  }
  return "/documents";
}

export default function AuthForm({ mode }: { mode: "login" | "signup" }) {
  const signup = mode === "signup";
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api(`/auth/${mode}`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(signup ? { name: name.trim() || null, email, password } : { email, password }),
      });
      window.location.assign(safeNext()); // a full load: every part of the page sees the new session
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  return (
    <div className="auth-wrap">
      <form className="card auth-card" onSubmit={submit}>
        <h1>{signup ? "Create your account" : "Sign in"}</h1>
        <p className="muted">
          {signup
            ? "You get a private workspace: only you can see the documents you upload."
            : "Welcome back to InvoiceLens."}
        </p>
        {error && <div className="alert alert-bad" role="alert">{error}</div>}
        {signup && (
          <label className="field">
            <span className="field-label">Name</span>
            <input className="input big" value={name} onChange={(e) => setName(e.target.value)}
              autoComplete="name" maxLength={200} />
          </label>
        )}
        <label className="field">
          <span className="field-label">Email</span>
          <input className="input big" type="email" required value={email} onChange={(e) => setEmail(e.target.value)}
            autoComplete="email" maxLength={320} />
        </label>
        <label className="field">
          <span className="field-label">Password</span>
          <input className="input big" type="password" required value={password}
            onChange={(e) => setPassword(e.target.value)} minLength={signup ? 10 : undefined} maxLength={256}
            autoComplete={signup ? "new-password" : "current-password"} />
          {signup && <span className="muted small">At least 10 characters.</span>}
        </label>
        <button className="btn btn-primary btn-lg" type="submit" disabled={busy}>
          {busy ? "Please wait…" : signup ? "Create account" : "Sign in"}
        </button>
        <p className="muted small">
          {signup
            ? <>Already have an account? <Link href="/login">Sign in</Link></>
            : <>New to InvoiceLens? <Link href="/signup">Create an account</Link></>}
        </p>
      </form>
    </div>
  );
}
