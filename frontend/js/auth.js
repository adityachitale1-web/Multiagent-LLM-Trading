// Sign-in / sign-up page, the user menu in the top bar, and the Admin page.
// The backend decides who may do what (backend/auth.py); this file only draws the screens.
import { api, $, h, esc, toast, isStreamlit, isPreview } from "./ui.js";

const PROFILES = { retail: "Retail trader", institutional: "Institutional player" };
const PROFILE_HELP = {
  retail: "Trading your own money: simple signals, guided strategies, position sizing for a personal account.",
  institutional: "Managing money for others: portfolio-level risk, desk controls, the full agent debate and reports.",
};

const profilePicker = (chosen = "retail") => `<div class="auth-profiles">
  ${Object.entries(PROFILES).map(([k, v]) => `<label class="auth-profile ${k === chosen ? "on" : ""}">
    <input type="radio" name="auth-profile" value="${k}" ${k === chosen ? "checked" : ""}>
    <b>${v}</b><small>${PROFILE_HELP[k]}</small></label>`).join("")}
</div>`;

function wirePicker(root) {
  root.querySelectorAll("input[name=auth-profile]").forEach((r) => (r.onchange = () =>
    root.querySelectorAll(".auth-profile").forEach((l) => l.classList.toggle("on", l.querySelector("input").checked))));
  return () => root.querySelector("input[name=auth-profile]:checked")?.value || "retail";
}

// The whole page while nobody is signed in.
export function renderSignIn(settings, error = "") {
  document.body.classList.add("signed-out");
  const page = h(`<div class="auth-page"><div class="auth-card">
    <div class="auth-brand">Navtark<small>Multi-agent LLM trading desk · paper money only</small></div>
    <h3>Sign in or create your account</h3>
    ${error ? `<div class="auth-error">${esc(error)}</div>` : ""}
    <div class="auth-label">I am a</div>
    ${profilePicker()}
    <p class="muted auth-note">This decides which features Navtark shows you. It is set once, when you sign up; after that only an admin can change it.</p>
    ${settings.google ? `<button class="btn primary auth-google" id="au-google">
      <svg viewBox="0 0 48 48" width="18" height="18"><path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"/><path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/><path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"/><path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z"/></svg>
      Continue with Google</button><p class="muted auth-note">Anyone can sign in with a Google account.</p>`
      : `<p class="muted auth-note">Google sign-in is not set up on this copy of the app yet (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env).</p>`}
    ${settings.preview ? `<p class="auth-preview">Preview: Google is simulated (type any name and email) and any password works for the three admin usernames. The real app uses your Google client and the admins' own passwords.</p>` : ""}
    ${settings.password ? `<details class="auth-admin" ${settings.google ? "" : "open"}><summary>Admin sign-in (Aditya, Geetanjali, Karan)</summary>
      <form id="au-form">
        <input id="au-user" placeholder="Username: aditya, geetanjali or karan" autocomplete="username" required>
        <input id="au-pass" type="password" placeholder="Password" autocomplete="current-password" required>
        <button class="btn primary" type="submit">Sign in</button>
      </form></details>` : ""}
  </div></div>`);
  document.body.appendChild(page);
  const profile = wirePicker(page);
  const g = $("#au-google", page);
  if (g && isPreview) g.onclick = () => previewGoogle(g, profile);     // no real Google inside the Claude preview
  else if (g) g.onclick = () => { location.href = `/auth/google/start?profile=${profile()}&next=${encodeURIComponent("/" + location.hash)}`; };
  const f = $("#au-form", page);
  if (f) f.onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/auth/login", { method: "POST", body: { username: $("#au-user", page).value, password: $("#au-pass", page).value, profile: profile() } });
      location.reload();
    } catch (err) { toast(err.message, true); }
  };
}

function previewGoogle(btn, profile) {
  const f = h(`<form class="auth-demo-google"><input id="dg-name" placeholder="Your name" required><input id="dg-email" type="email" placeholder="you@gmail.com" required>
    <button class="btn primary" type="submit">Sign in as this Google user</button></form>`);
  btn.replaceWith(f);
  f.onsubmit = async (e) => {
    e.preventDefault();
    try { await api("/api/auth/demo_google", { method: "POST", body: { name: $("#dg-name", f).value, email: $("#dg-email", f).value, profile: profile() } }); location.reload(); }
    catch (err) { toast(err.message, true); }
  };
}

// A user who signed in without picking (an account from before profiles existed) picks here.
export function renderChooseProfile(user) {
  document.body.classList.add("signed-out");
  const page = h(`<div class="auth-page"><div class="auth-card">
    <h3>Welcome, ${esc(user.name)}</h3>
    <p class="muted">One question before you start. It decides which features Navtark shows you.</p>
    <div class="auth-label">I am a</div>
    ${profilePicker()}
    <div class="foot" style="display:flex;gap:8px;margin-top:14px"><button class="btn" id="au-out">Sign out</button><span style="flex:1"></span><button class="btn primary" id="au-go">Continue</button></div>
  </div></div>`);
  document.body.appendChild(page);
  const profile = wirePicker(page);
  $("#au-go", page).onclick = async () => {
    try { await api("/api/auth/profile", { method: "POST", body: { profile: profile() } }); location.reload(); } catch (e) { toast(e.message, true); }
  };
  $("#au-out", page).onclick = signOut;
}

export async function signOut() {
  try { await api("/api/auth/logout", { method: "POST" }); } catch (e) { /* signing out anyway */ }
  if (isPreview) location.reload();
  else if (!isStreamlit) location.replace("/");     // in Streamlit the app reruns to its own sign-in page
}

// Top bar: who is signed in, their role and profile, and Sign out. Goes after the balance box.
export function mountUserMenu(user, authOn) {
  document.body.classList.toggle("is-admin", user.role === "admin");
  if (!authOn) return;                             // sign-in switched off: nobody to show
  const initials = user.name.split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase();
  const box = h(`<div class="user-menu" tabindex="0">
    <span class="avatar">${esc(initials)}</span>
    <span class="who"><b>${esc(user.name.split(/\s+/)[0])}</b><small>${user.role === "admin" ? "Admin" : "Trader"}${user.profile ? " · " + (user.profile === "retail" ? "Retail" : "Institutional") : ""}</small></span>
    <div class="user-pop">
      <b>${esc(user.name)}</b><div class="muted">${esc(user.email || (user.provider === "password" ? "Signed in with admin password" : ""))}</div>
      <button class="btn small" id="um-out">Sign out</button>
    </div></div>`);
  const anchor = $(".balance-box");
  anchor ? anchor.after(box) : $(".topbar").appendChild(box);
  $("#um-out", box).onclick = signOut;
}

// Admin page: everyone who has signed in, and their profile.
export async function renderAdmin(view) {
  const draw = (r) => {
    view.innerHTML = "";
    view.appendChild(h(`<div class="panel" style="margin:14px">
      <div class="panel-h">Admin <span class="sub">who has signed in to this copy of the app</span></div>
      <p class="muted" style="margin:6px 0 12px">Admins: ${r.admins.map((a) => `${esc(a.name)} (${a.password_set ? "password set" : "no password yet"})`).join(", ")}.
        ${r.admin_emails_set ? `${r.admin_emails_set} Google address(es) on the admin list.` : "No Google addresses on the admin list yet (NAVTARK_ADMIN_EMAILS)."}</p>
      <table class="t"><thead><tr><th>Name</th><th>Email</th><th>Signed in with</th><th>Role</th><th>Profile</th><th>Sign-ins</th><th>Last seen</th></tr></thead>
      <tbody>${r.users.map((u) => `<tr><td>${esc(u.name)}</td><td>${esc(u.email)}</td><td>${u.provider === "password" ? "Password" : "Google"}</td>
        <td>${u.role === "admin" ? "<b>Admin</b>" : "Trader"}</td>
        <td><select data-id="${esc(u.id)}"><option value="">not picked</option>${Object.entries(PROFILES).map(([k, v]) => `<option value="${k}" ${u.profile === k ? "selected" : ""}>${v}</option>`).join("")}</select></td>
        <td class="mono">${u.logins}</td><td class="mono">${new Date(u.last_seen * 1000).toLocaleString()}</td></tr>`).join("")
        || `<tr><td colspan="7" class="muted">Nobody has signed in yet.</td></tr>`}</tbody></table>
    </div>`));
    view.querySelectorAll("select[data-id]").forEach((s) => (s.onchange = async () => {
      if (!s.value) return;
      try { draw(await api("/api/admin/users/profile", { method: "POST", body: { id: s.dataset.id, profile: s.value } })); toast("Profile changed"); }
      catch (e) { toast(e.message, true); }
    }));
  };
  try { draw(await api("/api/admin/users")); } catch (e) { view.innerHTML = `<p class="muted" style="margin:20px">${esc(e.message)}</p>`; }
}
