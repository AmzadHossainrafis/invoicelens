"use client";
import { useState } from "react";
import { useSession } from "@/components/Session";
import { Empty, ErrorBox } from "@/components/ui";
import { api, fmtTime, isAdmin, Member, Role } from "@/lib/api";
import { useApi } from "@/lib/hooks";

const ROLES: { value: Role; label: string; help: string }[] = [
  { value: "viewer", label: "Viewer", help: "sees everything, changes nothing" },
  { value: "member", label: "Member", help: "uploads, and corrects what they uploaded" },
  { value: "admin", label: "Admin", help: "corrects anything, manages members" },
  { value: "owner", label: "Owner", help: "everything, including owners" },
];

const json = (body: unknown) => ({ headers: { "content-type": "application/json" }, body: JSON.stringify(body) });

export default function WorkspacePage() {
  const { me, reload } = useSession();
  const members = useApi<{ members: Member[] }>("/workspace/members");
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [name, setName] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  if (me === undefined) return null;
  if (me === null) return <Empty>Sign in to see your workspace.</Empty>;
  const admin = isAdmin(me.role);
  const owner = me.role === "owner";

  /** Runs a change and shows the outcome; true when it succeeded. */
  async function run(action: () => Promise<unknown>, done: string): Promise<boolean> {
    setError(null);
    setNotice(null);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return false;
    }
    setNotice(done);
    members.reload();
    reload();
    return true;
  }

  return (
    <>
      <h1>Workspace</h1>
      <p className="muted">
        Everything uploaded here is visible to this workspace&apos;s members only. You are signed in as{" "}
        <b>{me.user.email}</b>, with the <b>{me.role}</b> role.
      </p>
      <ErrorBox message={error} />
      {notice && <div className="alert alert-ok">{notice}</div>}

      <section className="card">
        <h2>Name</h2>
        <div className="toolbar">
          <input className="input grow" value={name ?? me.workspace?.name ?? ""} disabled={!admin}
            onChange={(e) => setName(e.target.value)} aria-label="Workspace name" maxLength={200} />
          {admin && (
            <button className="btn" disabled={!name?.trim() || name === me.workspace?.name}
              onClick={() => run(() => api("/workspace", { method: "PATCH", ...json({ name: name?.trim() }) }), "Renamed")}>
              Rename
            </button>
          )}
        </div>
      </section>

      <section className="card">
        <h2>Members</h2>
        <ErrorBox message={members.error} />
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>Name</th><th>Email</th><th>Role</th><th>Joined</th><th /></tr></thead>
            <tbody>
              {members.data?.members.map((m) => {
                const self = m.id === me.user.id;
                const editable = admin && !self && (owner || m.role !== "owner");
                return (
                  <tr key={m.id}>
                    <td>{m.name ?? "—"}{self && <span className="muted"> (you)</span>}</td>
                    <td>{m.email}</td>
                    <td>
                      {editable ? (
                        <select className="input input-sm" value={m.role} aria-label={`Role of ${m.email}`}
                          onChange={(e) => run(() => api(`/workspace/members/${m.id}`,
                            { method: "PATCH", ...json({ role: e.target.value }) }), "Role changed")}>
                          {ROLES.filter((r) => owner || r.value !== "owner").map((r) =>
                            <option key={r.value} value={r.value}>{r.label}</option>)}
                        </select>
                      ) : <span className="badge badge-neutral">{m.role}</span>}
                    </td>
                    <td className="muted small">{fmtTime(m.joined_at)}</td>
                    <td className="num">
                      {(editable || self) && (
                        <button className="btn btn-sm" onClick={async () => {
                          if (!confirm(self ? "Leave this workspace?" : `Remove ${m.email} from this workspace?`)) return;
                          const ok = await run(() => api(`/workspace/members/${m.id}`, { method: "DELETE" }),
                            self ? "You left the workspace" : "Member removed");
                          // only once the API agreed: a refused leave (the last owner) stays here and shows why
                          if (ok && self) window.location.assign("/documents");
                        }}>
                          {self ? "Leave" : "Remove"}
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {admin && (
        <section className="card">
          <h2>Add a member</h2>
          <p className="muted small">They need an InvoiceLens account first: ask them to sign up, then add their email.</p>
          <form className="toolbar" onSubmit={(e) => {
            e.preventDefault();
            run(() => api("/workspace/members", { method: "POST", ...json({ email, role }) }), `${email} added`)
              .then((ok) => { if (ok) setEmail(""); }); // keep a mistyped address so it can be fixed
          }}>
            <input className="input grow" type="email" required placeholder="name@company.com" value={email}
              onChange={(e) => setEmail(e.target.value)} aria-label="Email of the person to add" />
            <select className="input" value={role} onChange={(e) => setRole(e.target.value as Role)} aria-label="Role">
              {ROLES.filter((r) => owner || r.value !== "owner").map((r) =>
                <option key={r.value} value={r.value}>{r.label}: {r.help}</option>)}
            </select>
            <button className="btn btn-primary" type="submit">Add</button>
          </form>
        </section>
      )}
    </>
  );
}
