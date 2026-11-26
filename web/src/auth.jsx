import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, ApiError, rupees } from "./api.js";

const Ctx = createContext(null);
export const useAuth = () => useContext(Ctx);

export function AuthProvider({ children }) {
  const [me, setMe] = useState({ loading: true, user: null });
  const refresh = useCallback(async () => {
    try { const d = await api("/auth/me"); setMe({ loading: false, ...d }); return d.user; }
    catch { setMe((m) => ({ ...m, loading: false })); return null; }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  // Full reload on logout: nothing of the previous account (takes, results, menus) stays on a shared screen.
  const logout = async () => { try { await api("/auth/logout", { method: "POST" }); } finally { location.assign("/"); } };
  return <Ctx.Provider value={{ ...me, refresh, logout }}>{children}</Ctx.Provider>;
}

function Modal({ title, onClose, children }) {
  useEffect(() => {
    const k = (e) => e.key === "Escape" && onClose?.();
    addEventListener("keydown", k);
    return () => removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/55 p-4 backdrop-blur-sm" role="dialog" aria-modal="true" aria-label={title}
      onMouseDown={(e) => e.target === e.currentTarget && onClose?.()}>
      <div className="faceplate rise w-full max-w-sm rounded-3xl p-5">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-lg font-bold tracking-tight">{title}</h2>
          {onClose && <button onClick={onClose} aria-label="Close" className="rounded-lg px-2 text-xl text-mist hover:text-fg">×</button>}
        </div>
        {children}
      </div>
    </div>
  );
}

const field = "w-full rounded-xl border border-fg/15 bg-fg/[.04] px-3 py-2.5 text-sm outline-none focus:border-ember";
const primary = "w-full rounded-xl bg-gradient-to-b from-[var(--ember-hi)] to-ember py-3 font-semibold text-white transition hover:brightness-110 disabled:opacity-50";

// Sign in / sign up / forgot password. `reason` explains why we're asking (e.g. before the first mix).
export function AuthModal({ reason, onClose, onDone }) {
  const { refresh, google_enabled } = useAuth();
  const [mode, setMode] = useState("signup");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault(); setErr(""); setMsg(""); setBusy(true);
    try {
      if (mode === "forgot") {
        await api("/auth/forgot-password", { method: "POST", json: { email } });
        setMsg("If that email has an account, a reset link is on its way.");
      } else {
        const d = await api(`/auth/${mode}`, { method: "POST", json: mode === "signup" ? { email, password, name } : { email, password } });
        if (mode === "signup" && !d.user) { setMsg("Check your inbox to continue."); return; }
        const u = await refresh();
        onDone?.(u);
      }
    } catch (e2) { setErr(e2.message); } finally { setBusy(false); }
  };

  const title = mode === "signup" ? "Create your free account" : mode === "login" ? "Welcome back" : "Reset your password";
  return (
    <Modal title={title} onClose={onClose}>
      {reason && mode !== "forgot" && <p className="mb-4 text-sm text-mist">{reason}</p>}
      {google_enabled && mode !== "forgot" && (<>
        <a href="/api/v1/auth/google/start" className="flex w-full items-center justify-center gap-2 rounded-xl border border-fg/15 py-2.5 text-sm font-semibold hover:bg-fg/5">
          <svg viewBox="0 0 24 24" className="size-4" aria-hidden="true"><path fill="#EA4335" d="M12 10.2v3.9h5.5c-.2 1.4-1.7 4.1-5.5 4.1-3.3 0-6-2.7-6-6.1s2.7-6.1 6-6.1c1.9 0 3.1.8 3.8 1.5l2.6-2.5C16.8 3.5 14.6 2.5 12 2.5 6.8 2.5 2.6 6.7 2.6 12s4.2 9.5 9.4 9.5c5.4 0 9-3.8 9-9.2 0-.6-.1-1.1-.2-1.6H12Z" /></svg>
          Continue with Google
        </a>
        <div className="my-3 flex items-center gap-3 text-xs text-mist"><span className="h-px flex-1 bg-fg/10" />or<span className="h-px flex-1 bg-fg/10" /></div>
      </>)}
      <form onSubmit={submit} className="space-y-2.5">
        {mode === "signup" && <input className={field} placeholder="Name (optional)" value={name} maxLength={80} onChange={(e) => setName(e.target.value)} autoComplete="name" />}
        <input className={field} type="email" required placeholder="Email" value={email} maxLength={254} onChange={(e) => setEmail(e.target.value)} autoComplete="email" />
        {mode !== "forgot" && (
          <input className={field} type="password" required placeholder={mode === "signup" ? "Password (10+ characters)" : "Password"}
            minLength={mode === "signup" ? 10 : 1} maxLength={128} value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete={mode === "signup" ? "new-password" : "current-password"} />
        )}
        {err && <p className="text-sm text-ember" role="alert">{err}</p>}
        {msg && <p className="text-sm text-mist" role="status">{msg}</p>}
        <button className={primary} disabled={busy}>
          {busy ? "One moment…" : mode === "signup" ? "Sign up" : mode === "login" ? "Log in" : "Send reset link"}
        </button>
      </form>
      <div className="mt-4 flex justify-between text-sm text-mist">
        {mode === "signup" ? <button onClick={() => setMode("login")} className="hover:text-fg">I have an account</button>
          : <button onClick={() => setMode("signup")} className="hover:text-fg">Create an account</button>}
        {mode === "login" && <button onClick={() => setMode("forgot")} className="hover:text-fg">Forgot password?</button>}
        {mode === "forgot" && <button onClick={() => setMode("login")} className="hover:text-fg">Back to log in</button>}
      </div>
    </Modal>
  );
}

// Shown when the free mix is used up: rupee packs, paid with Razorpay when it's switched on.
export function Paywall({ info, onClose, onPaid }) {
  const { user, refresh, payments_enabled } = useAuth();
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const loadCheckout = () => new Promise((res, rej) => {
    if (window.Razorpay) return res();
    const s = document.createElement("script");
    s.src = "https://checkout.razorpay.com/v1/checkout.js"; s.onload = res; s.onerror = () => rej(new Error("Couldn't load the payment window."));
    document.head.appendChild(s);
  });
  const buy = async (plan) => {
    setErr(""); setBusy(plan.id);
    try {
      const o = await api("/billing/orders", { method: "POST", json: { plan_id: plan.id } });
      await loadCheckout();
      new window.Razorpay({
        key: o.key_id, order_id: o.order_id, amount: o.amount, currency: o.currency, name: o.name, description: o.description,
        prefill: o.prefill, theme: { color: "#ff5a36" },
        handler: async (resp) => {
          try { await api("/billing/verify", { method: "POST", json: resp }); await refresh(); onPaid?.(); }
          catch (e) { setErr(e.message); }
        },
        modal: { ondismiss: () => setBusy("") },
      }).open();
    } catch (e) { setErr(e.message); setBusy(""); }
  };
  return (
    <Modal title="Keep mixing" onClose={onClose}>
      <p className="mb-4 text-sm text-mist">{info?.message || "You've used your free mix."} {user ? `You have ${user.credits} credit${user.credits === 1 ? "" : "s"}.` : ""}</p>
      <div className="space-y-2">
        {(info?.plans ?? []).map((p) => (
          <button key={p.id} onClick={() => buy(p)} disabled={!payments_enabled || !!busy}
            className="slot flex w-full items-center justify-between rounded-2xl px-4 py-3 text-left transition hover:bg-fg/[.06] disabled:opacity-60">
            <span><span className="font-semibold">{p.name}</span><span className="block text-xs text-mist">{rupees(Math.round(p.price_paise / p.credits))} per mix</span></span>
            <span className="text-lg font-bold">{busy === p.id ? "…" : rupees(p.price_paise)}</span>
          </button>
        ))}
      </div>
      {!payments_enabled && <p className="mt-3 text-xs text-mist">Online payment opens soon. Until then, contact us and we'll add credits to your account.</p>}
      {err && <p className="mt-3 text-sm text-ember" role="alert">{err}</p>}
      <p className="mt-3 text-[11px] text-mist/70">Prices in Indian rupees, incl. taxes. Credits never expire. A failed mix gives the credit back.</p>
    </Modal>
  );
}

export function ResetPassword({ token, onDone }) {
  const [pw, setPw] = useState("");
  const [err, setErr] = useState("");
  const [ok, setOk] = useState(false);
  const submit = async (e) => {
    e.preventDefault(); setErr("");
    try { await api("/auth/reset-password", { method: "POST", json: { token, password: pw } }); setOk(true); }
    catch (e2) { setErr(e2.message); }
  };
  return (
    <Modal title="Choose a new password" onClose={onDone}>
      {ok ? (<><p className="text-sm">Password changed. Log in with your new password.</p>
        <button className={`${primary} mt-4`} onClick={onDone}>Continue</button></>) : (
        <form onSubmit={submit} className="space-y-2.5">
          <input className={field} type="password" required minLength={10} maxLength={128} placeholder="New password (10+ characters)"
            value={pw} onChange={(e) => setPw(e.target.value)} autoComplete="new-password" />
          {err && <p className="text-sm text-ember" role="alert">{err}</p>}
          <button className={primary}>Save password</button>
        </form>)}
    </Modal>
  );
}

// The account chip in the header.
export function UserMenu({ onSignIn }) {
  const { user, loading, logout } = useAuth();
  const [open, setOpen] = useState(false);
  if (loading) return null;
  if (!user) return <button onClick={onSignIn} className="glass rounded-full px-3.5 py-1.5 text-sm font-medium hover:bg-fg/10">Sign in</button>;
  const credits = user.role === "admin" ? "Admin · unlimited"     // admins never pay (server: charged = "admin")
    : user.free_left ? `${user.free_left} free` : `${user.credits} credit${user.credits === 1 ? "" : "s"}`;
  return (
    <div className="relative">
      <button onClick={() => setOpen((o) => !o)} className="glass flex items-center gap-2 rounded-full px-3 py-1.5 text-sm" aria-expanded={open}>
        <span className="grid size-5 place-items-center rounded-full bg-ember text-[11px] font-bold text-white">{(user.name || user.email)[0].toUpperCase()}</span>
        <span className="hidden sm:inline">{credits}</span>
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-56 rounded-2xl border border-fg/10 bg-pop p-2 text-sm shadow-2xl shadow-black/40 backdrop-blur-xl" onMouseLeave={() => setOpen(false)}>
          <div className="px-2 py-1.5 text-mist"><div className="truncate text-fg">{user.email}</div>{user.role === "admin" ? "Unlimited mixes" : `${credits} left`}</div>
          {user.role === "admin" && <a href="/admin" className="block rounded-lg px-2 py-1.5 hover:bg-fg/10">Admin panel</a>}
          <button onClick={() => { setOpen(false); logout(); }} className="block w-full rounded-lg px-2 py-1.5 text-left hover:bg-fg/10">Log out</button>
        </div>
      )}
    </div>
  );
}

export function VerifyBanner() {
  const { user } = useAuth();
  const [sent, setSent] = useState(false);
  if (!user || user.email_verified) return null;
  const resend = async () => { try { await api("/auth/resend-verification", { method: "POST" }); setSent(true); } catch (e) { if (e instanceof ApiError) setSent(true); } };
  return (
    <div className="glass mt-3 rounded-2xl px-4 py-2.5 text-sm">
      Confirm your email to use your free mix. {sent ? <span className="text-mist">Sent, check your inbox.</span>
        : <button onClick={resend} className="font-semibold text-ember">Resend link</button>}
    </div>
  );
}
