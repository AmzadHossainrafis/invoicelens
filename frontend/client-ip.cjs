/**
 * Preloaded before the Next.js server (node -r ./client-ip.cjs server.js).
 *
 * Next.js keeps any X-Forwarded-For a client sends, and only fills it in when it's missing, so
 * the API proxy can't tell a real one from a forged one. The proxy passes the client address to
 * the API for its rate limits (sign-in, sign-up), so a forged header would get around them.
 *
 * Here, before Next.js sees a request, X-Forwarded-For is replaced with one trusted address: the
 * TCP peer when TRUST_PROXY_HOPS is 0 (no reverse proxy in front), or the address that many
 * entries from the right of the chain when there are trusted proxies in front, which append the
 * address they saw. X-Forwarded-Host and -Proto are dropped when no proxy is trusted, so Next.js
 * fills them in from the request itself.
 */
const http = require("http");

const HOPS = Math.max(0, Number.parseInt(process.env.TRUST_PROXY_HOPS ?? "0", 10) || 0);

function trustedClient(req) {
  const chain = String(req.headers["x-forwarded-for"] ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  chain.push(req.socket?.remoteAddress ?? "unknown");
  // entries left of the last HOPS trusted ones were written by the client and can't be believed
  return chain[Math.max(0, chain.length - 1 - HOPS)];
}

function onRequest(req) {
  req.headers["x-forwarded-for"] = trustedClient(req);
  delete req.headers["x-real-ip"];
  if (HOPS === 0) {
    delete req.headers["x-forwarded-host"];
    delete req.headers["x-forwarded-proto"];
  }
}

const createServer = http.createServer;
http.createServer = function (...args) {
  const server = createServer.apply(this, args);
  server.prependListener("request", onRequest); // runs before the Next.js handler
  return server;
};
