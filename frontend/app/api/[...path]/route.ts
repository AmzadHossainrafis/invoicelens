/**
 * Server-side proxy to the FastAPI backend.
 * The browser calls /api/..., and this route adds the secret X-API-Key header, so the key
 * never reaches the browser. Only known backend routes are forwarded.
 */
import { NextRequest } from "next/server";

export const dynamic = "force-dynamic";

const BACKEND = process.env.BACKEND_URL ?? "http://localhost:8000";
const ALLOWED_ROOTS = new Set(["documents", "invoices", "search", "stats", "health"]);
const PASS_RESPONSE_HEADERS = ["content-type", "content-disposition", "content-length"];

async function proxy(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  if (!path.length || !ALLOWED_ROOTS.has(path[0]) || path.some((p) => p === ".." || p.includes("/"))) {
    return Response.json({ detail: "Not found" }, { status: 404 });
  }
  const url = `${BACKEND}/${path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;

  const headers = new Headers({ "X-API-Key": process.env.API_KEY ?? "" });
  const ct = req.headers.get("content-type");
  if (ct) headers.set("content-type", ct);

  const hasBody = !["GET", "HEAD"].includes(req.method);
  let upstream: Response;
  try {
    upstream = await fetch(url, {
      method: req.method,
      headers,
      body: hasBody ? req.body : undefined,
      // stream uploads straight through instead of buffering them in memory
      ...(hasBody ? { duplex: "half" } : {}),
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
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

export { proxy as GET, proxy as POST, proxy as PATCH };
