"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useSession } from "@/components/Session";

const APP_LINKS = [
  { href: "/documents", label: "Documents" },
  { href: "/invoices", label: "Invoices" },
  { href: "/search", label: "Search" },
];

export default function Nav() {
  const path = usePathname();
  const { me, signOut, switchWorkspace } = useSession();
  const links = [{ href: "/", label: "Home" }, ...(me ? APP_LINKS : [])];
  const active = (href: string) => (href === "/" ? path === "/" : path.startsWith(href));
  return (
    <header className="topbar">
      <div className="container topbar-inner">
        <Link href="/" className="brand">
          <span className="brand-mark" aria-hidden>◎</span> InvoiceLens
        </Link>
        <nav aria-label="Main">
          {links.map((l) => (
            <Link key={l.href} href={l.href} className={active(l.href) ? "nav-link active" : "nav-link"}
              aria-current={active(l.href) ? "page" : undefined}>
              {l.label}
            </Link>
          ))}
        </nav>
        <div className="spacer" />
        {me === null && (
          <div className="btn-row">
            <Link href="/login" className="btn btn-sm">Sign in</Link>
            <Link href="/signup" className="btn btn-sm btn-primary">Sign up</Link>
          </div>
        )}
        {me && (
          <div className="account">
            {me.workspaces.length > 1 ? (
              <select className="input input-sm" aria-label="Workspace" value={me.workspace?.id}
                onChange={(e) => switchWorkspace(e.target.value).catch((err) => {
                  // e.g. removed from that workspace meanwhile: say so, and stay where we are
                  alert(`Could not switch workspace: ${err instanceof Error ? err.message : String(err)}`);
                })}>
                {me.workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
              </select>
            ) : null}
            <Link href="/workspace" className={active("/workspace") ? "nav-link active" : "nav-link"}
              title={`${me.workspace?.name} · ${me.role}`}>
              {me.user.name || me.user.email}
            </Link>
            <button className="btn btn-sm" onClick={signOut}>Sign out</button>
          </div>
        )}
      </div>
    </header>
  );
}
