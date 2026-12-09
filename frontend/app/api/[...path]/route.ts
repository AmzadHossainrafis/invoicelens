/**
 * Server-side proxy to the FastAPI backend.
 *
 * The browser calls /api/..., and this route adds the secret X-API-Key header, so the key never
 * reaches the browser. Only known backend routes are forwarded.
 *
 * Sessions: when /auth/login or /auth/signup succeeds, the session token is taken out of the
 * response and stored in an HttpOnly cookie, which page scripts can't read (so an injected script
 * can't steal it). Every later request sends it on to the API as a Bearer token.
 */
import { NextRequest } from "next/server";

export const dynamic = "force-dynamic";

const BACKEND = process.env.BACKEND_URL ?? "http://localhost:8000";
const ALLOWED_ROOTS = new Set(["documents", "invoices", "search", "stats", "health", "auth", "workspace"]);
const PASS_RESPONSE_HEADERS = ["content-type", "content-disposition", "content-length"];
const COOKIE = "il_session";
const SESSION_DAYS = Number(process.env.SESSION_DAYS ?? 14);
const ISSUES_SESSION = new Set(["auth/login", "auth/signup"]);

function isHttps(req: NextRequest): boolean {
  return (req.headers.get("x-forwarded-proto") ?? req.nextUrl.protocol.replace(":", "")) === "https";
}

function sessionCookie(req: NextRequest, token: string, maxAge: number): string {
  return [`${COOKIE}=${token}`, "Path=/", "HttpOnly", "SameSite=Lax", `Max-Age=${maxAge}`,
    ...(isHttps(req) ? ["Secure"] : [])].join("; ");
}

/** Cross-site request forgery: state-changing requests must come from this site's own pages. */
function sameOrigin(req: NextRequest): boolean {
  const origin = req.headers.get("origin");
  if (!origin) return true; // same-origin fetches from older browsers; SameSite=Lax still applies
  const host = req.headers.get("x-forwarded-host") ?? req.headers.get("host");
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}

/**
 * The client's address, for the API's rate limits. In the Docker image, client-ip.cjs has already
 * replaced X-Forwarded-For with the one address it trusts (see TRUST_PROXY_HOPS), so a browser
 * can't choose its own. Under `next dev` there's no such step: don't expose dev servers.
 */
function clientIp(req: NextRequest): string {
  return (req.headers.get("x-forwarded-for")?.split(",")[0] ?? "direct").trim();
}

async function proxy(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  if (!path.length || !ALLOWED_ROOTS.has(path[0]) || path.some((p) => p === ".." || p.includes("/"))) {
    return Response.json({ detail: "Not found" }, { status: 404 });
  }
  const route = path.join("/");
  const writes = !["GET", "HEAD"].includes(req.method);
  if (writes && !sameOrigin(req)) {
    return Response.json({ detail: "Cross-site request refused" }, { status: 403 });
  }
  const url = `${BACKEND}/${path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;

  const token = req.cookies.get(COOKIE)?.value;
  if (route === "auth/me" && !token) {
    // asked on every page load: with no cookie the answer is known, so no 401 noise for visitors
    return Response.json({ user: null });
  }
  // X-Client-IP is always set here, never passed on from the browser: the API trusts it for rate limits
  const headers = new Headers({ "X-API-Key": process.env.API_KEY ?? "", "X-Client-IP": clientIp(req) });
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const ct = req.headers.get("content-type");
  if (ct) headers.set("content-type", ct);

  let upstream: Response;
  try {
    upstream = await fetch(url, {
      method: req.method,
      headers,
      body: writes ? req.body : undefined,
      // stream uploads straight through instead of buffering them in memory
      ...(writes ? { duplex: "half" } : {}),
      cache: "no-store",
    } as RequestInit);
  } catch {
    return Response.json({ detail: "Backend unavailable" }, { status: 502 });
  }

  const out = new Headers();
  for (const h of PASS_RESPONSE_HEADERS) {
    const v = upstream.headers.get(h);
    if (v) out.set(h, v);
  }

  if (ISSUES_SESSION.has(route) && upstream.ok) {
    // keep the token server-side: into the cookie, out of the body the page sees
    const { token: issued, ...rest } = await upstream.json();
    out.set("set-cookie", sessionCookie(req, issued, SESSION_DAYS * 86400));
    out.delete("content-length");
    return Response.json(rest, { status: upstream.status, headers: out });
  }
  // sign out only on a POST (same-origin checked above): a link or <img> on another site can send
  // a GET to /api/auth/logout, and that must not drop the cookie
  const loggedOut = route === "auth/logout" && req.method === "POST" && upstream.ok;
  if (loggedOut || (token && upstream.status === 401 && !ISSUES_SESSION.has(route))) {
    out.set("set-cookie", sessionCookie(req, "", 0)); // signed out, or the session expired
  }
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export { proxy as GET, proxy as POST, proxy as PATCH, proxy as DELETE };
