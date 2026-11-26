import { useEffect, useState } from "react";
import { api, rupees } from "./api.js";
import { useAuth } from "./auth.jsx";

// /admin: the server checks the admin role on every call; this page only hides the UI from others.
export default function Admin() {
  const { user, loading } = useAuth();
  const [tab, setTab] = useState("users");
  const [stats, setStats] = useState(null);
  useEffect(() => { if (user?.role === "admin") api("/admin/stats").then(setStats).catch(() => {}); }, [user]);
  if (loading) return null;
  if (user?.role !== "admin") return (
    <main className="mx-auto max-w-md p-8 text-center"><p className="text-mist">Admins only.</p><a href="/" className="text-ember">Back to VocalPreset</a></main>
  );
  return (
    <main className="mx-auto w-full max-w-6xl px-4 py-6 lg:px-10">
      <header className="mb-6 flex items-center justify-between">
        <a href="/" className="flex items-center gap-2"><span className="size-2.5 rounded-full bg-ember" /><span className="font-semibold">VocalPreset admin</span></a>
        <span className="text-sm text-mist">{user.email}</span>
      </header>
      {stats && (
        <div className="mb-6 grid grid-cols-2 gap-3 sm:grid-cols-5">
          {[["Users", stats.users], ["Takes", stats.takes], ["Paid mixes", stats.mixes_charged], ["Revenue", rupees(stats.revenue_paise)], ["Queue", stats.queue_depth]].map(([k, v]) => (
            <div key={k} className="faceplate rounded-2xl p-4"><div className="text-xs text-mist">{k}</div><div className="text-2xl font-bold">{v}</div></div>
          ))}
        </div>
      )}
      <nav className="mb-4 flex gap-1">
        {["users", "plans", "payments", "audit"].map((t) => (
          <button key={t} onClick={() => setTab(t)} className={`rounded-xl px-3 py-1.5 text-sm capitalize ${tab === t ? "bg-fg text-bg" : "text-mist hover:text-fg"}`}>{t}</button>
        ))}
      </nav>
      <div className="faceplate overflow-x-auto rounded-2xl p-4">
        {tab === "users" && <Users me={user} />}
        {tab === "plans" && <Plans />}
        {tab === "payments" && <Simple path="/admin/payments" k="payments" cols={["order_id", "plan_id", "amount_paise", "credits", "status", "created_at"]} />}
        {tab === "audit" && <Simple path="/admin/audit" k="events" cols={["at", "action", "user_id", "ip", "detail"]} />}
      </div>
    </main>
  );
}

function Users({ me }) {
  const [q, setQ] = useState("");
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState("");
  const load = () => api(`/admin/users?q=${encodeURIComponent(q)}`).then((d) => setRows(d.users)).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const patch = async (u, body) => { setErr(""); try { await api(`/admin/users/${u.id}`, { method: "PATCH", json: body }); load(); } catch (e) { setErr(e.message); } };
  const grant = async (u) => {
    const n = parseInt(prompt(`Credits to add for ${u.email} (negative to remove):`, "5"), 10);
    if (!Number.isFinite(n) || n === 0) return;
    try { await api(`/admin/users/${u.id}/credits`, { method: "POST", json: { credits: n, note: "manual" } }); load(); } catch (e) { setErr(e.message); }
  };
  return (<>
    <form onSubmit={(e) => { e.preventDefault(); load(); }} className="mb-3 flex gap-2">
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search email or name" maxLength={100}
        className="flex-1 rounded-xl border border-fg/15 bg-fg/[.04] px-3 py-2 text-sm outline-none" />
      <button className="rounded-xl bg-fg px-4 text-sm font-semibold text-bg">Search</button>
    </form>
    {err && <p className="mb-2 text-sm text-ember">{err}</p>}
    <table className="w-full text-left text-sm">
      <thead className="text-xs text-mist"><tr><th className="py-2">Email</th><th>Role</th><th>Verified</th><th>Free used</th><th>Credits</th><th>Status</th><th /></tr></thead>
      <tbody>{rows.map((u) => (
        <tr key={u.id} className="border-t border-fg/10">
          <td className="py-2">{u.email}{u.google && <span className="ml-1 text-xs text-mist">(Google)</span>}</td>
          <td>{u.role}</td><td>{u.email_verified ? "yes" : "no"}</td><td>{u.free_used}</td><td>{u.credits}</td>
          <td>{!u.is_active ? "disabled" : u.locked ? "locked" : "active"}</td>
          <td className="space-x-2 whitespace-nowrap text-right">
            <button onClick={() => grant(u)} className="text-ember">Credits</button>
            {u.locked && <button onClick={() => patch(u, { unlock: true })} className="text-mist hover:text-fg">Unlock</button>}
            {u.id !== me.id && <button onClick={() => patch(u, { role: u.role === "admin" ? "user" : "admin" })} className="text-mist hover:text-fg">{u.role === "admin" ? "Make user" : "Make admin"}</button>}
            {u.id !== me.id && <button onClick={() => patch(u, { is_active: !u.is_active })} className="text-mist hover:text-fg">{u.is_active ? "Disable" : "Enable"}</button>}
          </td>
        </tr>))}
      </tbody>
    </table>
  </>);
}

function Plans() {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState("");
  const load = () => api("/admin/plans").then((d) => setRows(d.plans)).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);
  const save = async (p) => { setErr(""); try { await api("/admin/plans", { method: "PUT", json: p }); load(); } catch (e) { setErr(e.message); } };
  const edit = (i, k, v) => setRows((r) => r.map((p, j) => (j === i ? { ...p, [k]: v } : p)));
  const inp = "w-24 rounded-lg border border-fg/15 bg-fg/[.04] px-2 py-1";
  return (<>
    {err && <p className="mb-2 text-sm text-ember">{err}</p>}
    <table className="w-full text-left text-sm">
      <thead className="text-xs text-mist"><tr><th className="py-2">Id</th><th>Name</th><th>Credits</th><th>Price (₹)</th><th>Active</th><th /></tr></thead>
      <tbody>{rows.map((p, i) => (
        <tr key={p.id} className="border-t border-fg/10">
          <td className="py-2 font-mono">{p.id}</td>
          <td><input className={`${inp} w-36`} value={p.name} maxLength={40} onChange={(e) => edit(i, "name", e.target.value)} /></td>
          <td><input className={inp} type="number" min={1} value={p.credits} onChange={(e) => edit(i, "credits", +e.target.value)} /></td>
          <td><input className={inp} type="number" min={1} step="1" value={p.price_paise / 100} onChange={(e) => edit(i, "price_paise", Math.round(+e.target.value * 100))} /></td>
          <td><input type="checkbox" checked={p.active} onChange={(e) => edit(i, "active", e.target.checked)} /></td>
          <td className="text-right"><button onClick={() => save(p)} className="text-ember">Save</button></td>
        </tr>))}
      </tbody>
    </table>
  </>);
}

function Simple({ path, k, cols }) {
  const [rows, setRows] = useState([]);
  useEffect(() => { api(path).then((d) => setRows(d[k])).catch(() => {}); }, [path, k]);
  const show = (v) => (v && typeof v === "object" ? JSON.stringify(v) : String(v ?? ""));
  return (
    <table className="w-full text-left text-xs">
      <thead className="text-mist"><tr>{cols.map((c) => <th key={c} className="py-2 pr-3">{c}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={i} className="border-t border-fg/10">{cols.map((c) => <td key={c} className="max-w-[28ch] truncate py-1.5 pr-3">{show(r[c])}</td>)}</tr>)}</tbody>
    </table>
  );
}
