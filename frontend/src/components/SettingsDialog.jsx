import { useEffect, useRef, useState } from "react";
import { api } from "../api/client.js";
import { CloseIcon, MoonIcon, SunIcon } from "./Icons.jsx";
import { MODE_INFO } from "./ModeSwitch.jsx";
import { speak, ttsSupported, useVoices } from "../lib/speech.js";

const THEMES = [
  { key: "system", label: "System" },
  { key: "light", label: "Light", Icon: SunIcon },
  { key: "dark", label: "Dark", Icon: MoonIcon },
];

const RATES = [{ value: 0.75, label: "Slow" }, { value: 1, label: "Normal" },
               { value: 1.25, label: "Fast" }, { value: 1.5, label: "Faster" }];

/** Read answers aloud: on/off, voice and speed. */
function ReadAloudSettings({ settings, set }) {
  const voices = useVoices();
  if (!ttsSupported) {
    return (
      <section className="setting">
        <span className="setting-label">Read answers aloud</span>
        <p className="setting-hint">This browser can't read text aloud. Use Chrome or Edge.</p>
      </section>
    );
  }
  // English and Kiswahili voices first, then the rest.
  const useful = (v) => /^(en|sw)/i.test(v.lang);
  const sorted = [...voices.filter(useful), ...voices.filter((v) => !useful(v))];
  return (
    <section className="setting">
      <span className="setting-label" id="read-label">Read answers aloud</span>
      <p className="setting-hint">Sound plays through your computer's speaker. To use an external
        speaker, connect it and choose it as the output in Windows (the speaker icon on the
        taskbar). Every answer also has a speaker button to read it on demand.</p>
      <label className="check-row">
        <input type="checkbox" checked={settings.autoRead}
          onChange={(e) => set({ autoRead: e.target.checked })} />
        Read every new answer aloud automatically
      </label>
      <div className="read-row">
        <label htmlFor="settings-voice">Voice</label>
        <select id="settings-voice" value={settings.voiceName}
          onChange={(e) => set({ voiceName: e.target.value })}>
          <option value="">Automatic (matches your voice-typing language)</option>
          {sorted.map((v) => (
            <option key={v.voiceURI || v.name} value={v.name}>{v.name} ({v.lang})</option>
          ))}
        </select>
      </div>
      <div className="segmented" role="radiogroup" aria-label="Reading speed">
        {RATES.map(({ value, label }) => (
          <button key={value} type="button" role="radio" aria-checked={settings.readRate === value}
            className={settings.readRate === value ? "active" : ""}
            onClick={() => set({ readRate: value })}>{label}</button>
        ))}
      </div>
      <button type="button" className="ghost test-voice"
        onClick={() => speak("Hello! This is how AI in Ideal will read your answers.",
          settings.micLang || "en-KE", { voiceName: settings.voiceName, rate: settings.readRate })}>
        Test voice
      </button>
    </section>
  );
}

const ACCESS_STATUS = {
  ready: "Can use Agent tools",
  unconfirmed: "Waiting for them to confirm their email",
  no_account: "No account yet: they need to register with this email",
  suspended: "Suspended: Tickets and Analytics are blocked",
};

/** Super admins only: who else may see the Agent tools (Tickets, Analytics). */
function AgentAccessSettings() {
  const [grants, setGrants] = useState(null);
  const [email, setEmail] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.listAccess().then(setGrants).catch((e) => { setGrants([]); setError(e.message); });
  }, []);

  async function grant(e) {
    e.preventDefault();
    const emails = email.split(/[,;\s]+/).map((x) => x.trim()).filter(Boolean);
    if (!emails.length) return;
    setBusy(true);
    setError("");
    const failed = [];
    for (const one of emails) {
      try {
        const entry = await api.grantAccess(one);
        setGrants((list) => [...(list || []).filter((g) => g.email !== entry.email), entry]
          .sort((a, b) => a.email.localeCompare(b.email)));
      } catch (err) {
        failed.push(one);
        setError(`${one}: ${err.message}`);
      }
    }
    setEmail(failed.join(", "));
    setBusy(false);
  }

  async function toggleSuspend(g) {
    setError("");
    try {
      const entry = await api.suspendAccess(g.email, !g.suspended);
      setGrants((list) => list.map((x) => (x.email === entry.email ? entry : x)));
    } catch (err) {
      setError(err.message);
    }
  }

  async function revoke(target) {
    if (!window.confirm(`Remove Agent tools access for ${target}?`)) return;
    setError("");
    try {
      await api.revokeAccess(target);
      setGrants((list) => list.filter((g) => g.email !== target));
    } catch (err) {
      setError(err.message);
    }
  }

  return (
    <section className="setting">
      <span className="setting-label">Agent access</span>
      <p className="setting-hint">People listed here open Tickets and Analytics from the sidebar
        with their own account, once they've confirmed their email. Suspend blocks them but
        keeps them on the list; Remove takes them off. Both take effect straight away. This
        doesn't give them private HR or payroll data.</p>
      <form className="access-add" onSubmit={grant}>
        <input type="text" value={email} onChange={(e) => setEmail(e.target.value)}
          placeholder="name@company.com (several: separate with commas)"
          aria-label="Email to give access" disabled={busy} />
        <button type="submit" className="primary" disabled={busy || !email.trim()}>
          {busy ? "Adding…" : "Give access"}</button>
      </form>
      {error && <p className="error" role="alert">{error}</p>}
      {grants === null ? <p className="setting-hint">Loading…</p>
        : grants.length === 0 ? <p className="setting-hint">Nobody else has access yet.</p>
        : (
          <ul className="access-list">
            {grants.map((g) => (
              <li key={g.email}>
                <div>
                  <span className="access-email">{g.email}</span>
                  <span className={`access-status ${g.status}`}>{ACCESS_STATUS[g.status]}</span>
                </div>
                <div className="access-actions">
                  <button type="button" className="ghost" onClick={() => toggleSuspend(g)}
                    aria-label={`${g.suspended ? "Restore" : "Suspend"} access for ${g.email}`}>
                    {g.suspended ? "Restore" : "Suspend"}</button>
                  <button type="button" className="ghost" onClick={() => revoke(g.email)}
                    aria-label={`Remove access for ${g.email}`}>Remove</button>
                </div>
              </li>
            ))}
          </ul>
        )}
    </section>
  );
}

const passwordOk = (p) => p.length >= 8 && p.length <= 128 && /[A-Za-z]/.test(p) && /\d/.test(p);

/** Super admins only: reset the shared agent login's password with an emailed code. */
function AgentPasswordSettings() {
  const [step, setStep] = useState("start");   // start | code | done
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function run(fn) {
    setBusy(true);
    setError("");
    try { await fn(); } catch (err) { setError(err.message); } finally { setBusy(false); }
  }

  const sendCode = () => run(async () => {
    const res = await api.agentForgotPassword();
    setNotice(res.message);
    setStep("code");
  });

  function submit(e) {
    e.preventDefault();
    if (!/^\d{6}$/.test(code)) return setError("Enter the 6-digit code from the email");
    if (!passwordOk(password)) return setError("Use at least 8 characters, with a letter and a number");
    if (password !== confirm) return setError("The passwords don't match");
    run(async () => {
      await api.agentResetPassword(code, password);
      setStep("done");
      setCode(""); setPassword(""); setConfirm("");
    });
  }

  return (
    <section className="setting">
      <span className="setting-label">Agent login password</span>
      <p className="setting-hint">The shared agent sign-in (username and password). Only super
        admins can reset it. The code goes to the agent email (AGENT_EMAIL), and anyone signed
        in with the old password is signed out.</p>
      {step === "start" && (
        <button type="button" className="ghost" onClick={sendCode} disabled={busy}>
          {busy ? "Sending…" : "Email me a reset code"}</button>
      )}
      {step === "code" && (
        <form className="agent-pw-form" onSubmit={submit} noValidate>
          {notice && <p className="setting-hint" role="status">{notice}</p>}
          <input className="code-input" value={code} inputMode="numeric" maxLength={6}
            autoComplete="one-time-code" placeholder="6-digit code" aria-label="6-digit code"
            onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} />
          <input type="password" value={password} maxLength={128} autoComplete="new-password"
            placeholder="New agent password" aria-label="New agent password"
            onChange={(e) => setPassword(e.target.value)} />
          <input type="password" value={confirm} maxLength={128} autoComplete="new-password"
            placeholder="Confirm new password" aria-label="Confirm new agent password"
            onChange={(e) => setConfirm(e.target.value)} />
          <div className="agent-pw-actions">
            <button type="submit" className="primary" disabled={busy}>
              {busy ? "Saving…" : "Change password"}</button>
            <button type="button" className="ghost" onClick={sendCode} disabled={busy}>
              Resend code</button>
          </div>
        </form>
      )}
      {step === "done" && (
        <p className="setting-hint" role="status">Agent password changed.{" "}
          <button type="button" className="link-button" onClick={() => { setStep("start"); setNotice(""); }}>
            Change it again</button></p>
      )}
      {error && <p className="error" role="alert">{error}</p>}
    </section>
  );
}

/** Settings are saved as soon as they change; "Done" just closes the dialog. */
export default function SettingsDialog({ settings, onChange, onClose, chatCount, onDeleteAll,
  account }) {
  const dialogRef = useRef(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  // Runs once per opening: focus the first field, Escape closes, Tab stays inside,
  // and focus returns to where it was (the profile menu) on close.
  useEffect(() => {
    const prev = document.activeElement;
    dialogRef.current?.querySelector("input")?.focus();
    const onKey = (e) => {
      if (e.key === "Escape") closeRef.current();
      // Keep Tab inside the dialog.
      if (e.key === "Tab" && dialogRef.current) {
        const f = [...dialogRef.current.querySelectorAll("button, input")].filter((el) => !el.disabled);
        if (!f.length) return;
        if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f.at(-1).focus(); }
        else if (!e.shiftKey && document.activeElement === f.at(-1)) { e.preventDefault(); f[0].focus(); }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("keydown", onKey); prev?.focus?.(); };
  }, []);

  const set = (patch) => onChange({ ...settings, ...patch });

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="settings-title"
        ref={dialogRef}>
        <div className="modal-head">
          <h2 id="settings-title">Settings</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close settings">
            <CloseIcon />
          </button>
        </div>

        {account ? (
          <section className="setting">
            <span className="setting-label">Account</span>
            <p className="account-line"><strong>{account.name}</strong> · {account.email}</p>
            <p className="setting-hint">Your chats are saved to this account, on any device.</p>
            {account.is_super_admin && <p className="setting-hint">You're a super admin.</p>}
          </section>
        ) : (
          <section className="setting">
            <label htmlFor="settings-name" className="setting-label">Your name</label>
            <p className="setting-hint">Shown on your profile and on new chats you start.</p>
            <input id="settings-name" value={settings.name} maxLength={120} placeholder="Guest"
              onChange={(e) => set({ name: e.target.value })} />
          </section>
        )}

        <section className="setting">
          <span className="setting-label" id="theme-label">Appearance</span>
          <div className="segmented" role="radiogroup" aria-labelledby="theme-label">
            {THEMES.map(({ key, label, Icon }) => (
              <button key={key} type="button" role="radio" aria-checked={settings.theme === key}
                className={settings.theme === key ? "active" : ""}
                onClick={() => set({ theme: key })}>
                {Icon && <Icon width={16} height={16} />} {label}
              </button>
            ))}
          </div>
        </section>

        <section className="setting">
          <span className="setting-label" id="mode-label">Default mode for new chats</span>
          <p className="setting-hint">You can still switch at the top of any chat.</p>
          <div className="segmented" role="radiogroup" aria-labelledby="mode-label">
            {Object.entries(MODE_INFO).map(([key, { label, Icon }]) => (
              <button key={key} type="button" role="radio" aria-checked={settings.defaultMode === key}
                className={settings.defaultMode === key ? "active" : ""}
                onClick={() => set({ defaultMode: key })}>
                <Icon width={16} height={16} /> {label}
              </button>
            ))}
          </div>
        </section>

        {account?.is_super_admin && <AgentAccessSettings />}
        {account?.is_super_admin && <AgentPasswordSettings />}

        <ReadAloudSettings settings={settings} set={set} />

        <section className="setting">
          <span className="setting-label">Chat history</span>
          <p className="setting-hint">
            {chatCount ? `${chatCount} chat${chatCount === 1 ? "" : "s"} saved ${account ? "in your account" : "in this browser"}.`
              : "No saved chats."}
          </p>
          <button className="danger-btn" onClick={onDeleteAll} disabled={!chatCount}>
            Delete all chats
          </button>
        </section>

        <div className="modal-foot">
          <button className="primary" onClick={onClose}>Done</button>
        </div>
      </div>
    </div>
  );
}
