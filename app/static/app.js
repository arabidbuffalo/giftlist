const $ = (s, el = document) => el.querySelector(s);
// state.admin = "the signed-in person owns the list on screen" (edit controls show only then)
const state = { items: [], admin: false, editing: null, me: null, owner: null, site: "Wishlists", effect: null,
                emailReset: false, signup: { open: true, invite_required: true }, lastInvite: null };

async function api(path, opts = {}) {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" }, credentials: "same-origin", ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return r.json();
}

const money = (v, cur = "USD") => v == null ? "" :
  new Intl.NumberFormat(undefined, { style: "currency", currency: cur || "USD" }).format(v);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ago = iso => {
  if (!iso) return "never";
  const m = Math.round((Date.now() - new Date(iso)) / 60000);
  if (m < 60) return `${m}m ago`;
  if (m < 2880) return `${Math.round(m / 60)}h ago`;
  return `${Math.round(m / 1440)}d ago`;
};

function sparkline(hist) {
  if (!hist || hist.length < 2) return "";
  const ps = hist.map(h => h.p), min = Math.min(...ps), max = Math.max(...ps);
  if (min === max) return "";
  const w = 64, h = 18;
  const d = ps.map((p, i) => `${i ? "L" : "M"}${(i / (ps.length - 1) * w).toFixed(1)},${(h - 2 - (p - min) / (max - min) * (h - 4)).toFixed(1)}`).join("");
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" aria-hidden="true"><path d="${d}"/></svg>`;
}

function card(it) {
  const img = it.image ? `<img src="${esc(it.image)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'noimg',textContent:'🎁'}))">`
                       : `<div class="noimg">🎁</div>`;
  const sale = it.on_sale;
  const amz = it.amazon_url && it.track_url !== it.amazon_url
    ? ` · <a href="${esc(it.amazon_url)}" target="_blank" rel="noopener">Amazon</a>` : "";
  const stale = it.last_error && !it.manual ? `<div class="warn">⚠ ${esc(it.last_error)}</div>` : "";
  const handNote = it.manual === 1 ? `<div class="hand muted">${it.price ? "Price entered by hand" : "No price yet"}</div>` : "";
  const oos = it.in_stock === 0 ? `<div class="oos">Out of stock</div>` : "";
  const pr = PRIORITY[it.priority || 0];
  const star = pr.label ? `<span class="star prio-${it.priority}">${pr.icon} ${pr.label}</span>` : "";
  const prioBtn = state.admin && !it.purchased
    ? `<button class="ghost prio-btn prio-${it.priority || 0}" data-prio="${it.id}" title="Priority: ${pr.label || "Normal"} (tap to change)"
         aria-label="Change priority, now ${pr.label || "Normal"}">${pr.icon || "☆"}</button>` : "";
  // "I'm getting this" (never shown on your own list)
  let claim = "", taken = false;
  if (state.owner && !state.isOwner && !it.purchased) {
    const c = it.claim;
    if (!c) claim = `<button class="claim-btn" data-claim="${it.id}">🎁 I'm getting this</button>`;
    else if (c.mine) claim = `<div class="claimed mine">✓ You're getting this <button class="ghost small-btn" data-unclaim="${it.id}">Undo</button></div>`;
    else { taken = true; claim = `<div class="claimed">${esc(c.by)} is getting this${state.me?.is_admin
             ? ` <button class="ghost small-btn" data-unclaim="${it.id}">Clear</button>` : ""}</div>`; }
  }
  return `
  <article class="card ${sale ? "on-sale" : ""} ${state.admin ? "has-edit" : ""} ${it.priority ? `prio-card-${it.priority}` : ""} ${taken ? "taken" : ""}" data-id="${it.id}">
    <a class="img" href="${esc(it.track_url)}" target="_blank" rel="noopener">${img}${star}</a>
    ${sale ? `<span class="ribbon">SALE${it.percent_off ? ` −${it.percent_off}%` : ""}</span>` : ""}
    <div class="body">
      <a class="name" href="${esc(it.track_url)}" target="_blank" rel="noopener" title="${esc(it.name)}">${esc(it.name || it.store)}</a>
      ${pr.label || (sale && it.percent_off) ? `<div class="tags">${pr.label ? `<span class="prio-inline prio-${it.priority}">${pr.icon} ${pr.label}</span>` : ""}${
        sale && it.percent_off ? `<span class="sale-inline">SALE −${it.percent_off}%</span>` : ""}</div>` : ""}
      ${it.notes ? `<div class="notes">${esc(it.notes)}</div>` : ""}
      ${oos}${stale}${handNote}
      <div class="price-row">
        <span class="price">${it.price ? money(it.price, it.currency) : "—"}</span>
        ${sale && it.was_price ? `<span class="was">${money(it.was_price, it.currency)}</span>` : ""}
        ${sale && it.was_price ? `<span class="save">Save ${money(it.was_price - it.price, it.currency)}</span>` : ""}
      </div>
      <div class="meta">
        <span class="store" title="Price checked ${ago(it.last_checked)}">${esc(it.store)}${amz}</span>
        ${sparkline(it.history)}
      </div>
      ${claim}
    </div>
    ${state.admin ? `<div class="card-tools">${prioBtn}<button class="ghost edit" data-edit="${it.id}" aria-label="Edit" title="Edit">✎</button></div>` : ""}
  </article>`;
}

const PRIORITY = [
  { icon: "", label: "" },
  { icon: "♥", label: "Really want" },
  { icon: "★", label: "Top pick" },
];
const byPriority = (a, b) => (b.priority || 0) - (a.priority || 0) || b.id - a.id;

// ---- view: large pictures / compact / list (remembered in this browser)
const VIEWS = ["large", "compact", "list"];
function getView() { try { const v = localStorage.getItem("gl_view"); return VIEWS.includes(v) ? v : "large"; } catch { return "large"; } }
function setView(v) {
  try { localStorage.setItem("gl_view", v); } catch {}
  applyView();
}
function applyView() {
  const v = getView();
  for (const g of [$("#grid"), $("#purchasedGrid")]) { g.classList.remove(...VIEWS.map(x => `view-${x}`)); g.classList.add(`view-${v}`); }
  document.querySelectorAll("[data-view]").forEach(b => b.setAttribute("aria-checked", b.dataset.view === v));
}
document.querySelectorAll("[data-view]").forEach(b => b.addEventListener("click", () => setView(b.dataset.view)));
applyView();

function render() {
  const saleOnly = $("#saleOnly").checked, sort = $("#sort").value;
  let active = state.items.filter(i => !i.purchased && (!saleOnly || i.on_sale));
  const bought = state.items.filter(i => i.purchased);
  const by = {
    "priority": byPriority,
    "price-asc": (a, b) => (a.price ?? 1e9) - (b.price ?? 1e9),
    "price-desc": (a, b) => (b.price ?? -1) - (a.price ?? -1),
    "discount": (a, b) => (b.percent_off || 0) - (a.percent_off || 0),
    "new": (a, b) => b.id - a.id,
  }[sort];
  if (by) active = [...active].sort(by);
  const takenByOther = i => i.claim && !i.claim.mine;
  active = [...active.filter(i => !takenByOther(i)), ...active.filter(takenByOther)];
  $("#grid").innerHTML = active.map(card).join("");
  $("#empty").hidden = state.items.length > 0;
  $("#empty").textContent = state.admin ? "Nothing here yet. Paste a product link above to add your first gift idea."
                                        : "Nothing on this list yet.";
  const nSale = state.items.filter(i => !i.purchased && i.on_sale).length;
  $("#count").textContent = `${state.items.length - bought.length} items` + (nSale ? ` · ${nSale} on sale` : "");
  $("#purchasedWrap").hidden = !bought.length || !state.admin;
  $("#purchasedCount").textContent = `(${bought.length})`;
  $("#purchasedGrid").innerHTML = bought.map(card).join("");
}

const possessive = n => n.endsWith("s") ? `${n}’` : `${n}’s`;

function upsert(item) {
  const i = state.items.findIndex(x => x.id === item.id);
  if (i >= 0) state.items[i] = { ...item, claim: "claim" in item ? item.claim : state.items[i].claim };
  else state.items.unshift(item);
  render();
}

function setStatus(msg, kind = "") {
  const el = $("#addStatus");
  el.hidden = !msg; el.className = `status ${kind}`; el.innerHTML = msg || "";
}

// ---- add
$("#addForm").addEventListener("submit", async e => {
  e.preventDefault();
  const url = $("#addUrl").value.trim();
  if (!url) return;
  const btn = $("#addBtn"); btn.disabled = true;
  setStatus(`<span class="spinner"></span>Reading the product page…`);
  try {
    const item = await api("/api/items", { method: "POST", body: { url, list: state.owner?.username } });
    upsert(item);
    $("#addUrl").value = "";
    if (item.needs_details) { setStatus(""); return openManual(item); }
    let msg = `Added “${esc(item.name)}”.`;
    if (item.variants?.length > 1) {
      const cur = item.variants.find(v => v.key === item.variant_key);
      msg += ` This page sells ${item.variants.length} versions${cur ? `; tracking <b>${esc(cur.title)}</b>` : ""}. Tap ✎ to pick a different one.`;
    }
    if (item.last_error) msg += ` ${esc(item.last_error)}`;
    setStatus(msg, item.last_error ? "error" : "");
  } catch (err) {
    setStatus(esc(err.message), "error");
  } finally { btn.disabled = false; }
});

// ---- edit dialog
const dlg = $("#editDlg"), form = $("#editForm");
// one-tap priority on the card: Normal → Really want → Top pick → Normal
document.addEventListener("click", async e => {
  const btn = e.target.closest?.("[data-prio]");
  if (!btn) return;
  const it = state.items.find(x => x.id == btn.dataset.prio);
  const next = ((it.priority || 0) + 1) % PRIORITY.length;
  it.priority = next; render();                     // show it right away
  try { upsert(await api(`/api/items/${it.id}`, { method: "PATCH", body: { priority: next } })); }
  catch (err) { alert(err.message); load(); }
});

document.addEventListener("click", e => {
  const id = e.target.dataset?.edit;
  if (!id) return;
  const it = state.items.find(x => x.id == id);
  state.editing = it;
  form.name.value = it.name || ""; form.price.value = it.price ?? ""; form.notes.value = it.notes || "";
  form.track_url.value = it.track_url || ""; form.image.value = it.image || ""; form.priority.value = it.priority || 0;
  const vs = it.variants || [];
  $("#variantRow").hidden = vs.length < 2;
  form.variant_key.innerHTML = vs.map(v => `<option value="${esc(v.key)}">${esc(v.title)} — ${money(v.price, it.currency)}</option>`).join("");
  form.variant_key.value = it.variant_key || "";
  dlg.classList.toggle("has-amz", !!it.amazon_url);
  $("#editPhotoBtn").textContent = "📷 Upload a photo";
  form.querySelector('[data-act="purchased"]').textContent = it.purchased ? "Move back to list" : "Mark purchased";
  form.querySelector('[data-act="use_amazon"]').hidden = it.track_url === it.amazon_url;
  const ids = [it.brand && `Brand: ${it.brand}`, it.mpn && `Model: ${it.mpn}`, it.gtin && `UPC: ${it.gtin}`].filter(Boolean).join(" · ");
  $("#editMeta").textContent = `Price checked ${ago(it.last_checked)}${ids ? " · " + ids : ""}`;
  dlg.showModal();
});

document.querySelectorAll("[data-close]").forEach(b => b.addEventListener("click", () => b.closest("dialog").close()));

form.addEventListener("submit", async e => {
  const it = state.editing, body = {};
  if (form.name.value.trim() !== (it.name || "")) body.name = form.name.value;
  if (form.notes.value !== (it.notes || "")) body.notes = form.notes.value;
  if (form.price.value && Number(form.price.value) !== it.price) body.price = Number(form.price.value);
  if (form.track_url.value.trim() !== it.track_url) body.track_url = form.track_url.value.trim();
  if (form.image.value.trim() !== (it.image || "")) body.image = form.image.value.trim();
  if (Number(form.priority.value) !== (it.priority || 0)) body.priority = Number(form.priority.value);
  const vk = form.variant_key.value;
  if (vk && vk !== (it.variant_key || "")) { body.variant_key = vk; delete body.price; }
  if (!Object.keys(body).length) return;
  try { upsert(await api(`/api/items/${it.id}`, { method: "PATCH", body })); }
  catch (err) { alert(err.message); }
});

form.addEventListener("click", async e => {
  const act = e.target.dataset?.act;
  if (!act) return;
  const it = state.editing, btn = e.target, label = btn.textContent;
  btn.disabled = true; btn.innerHTML = `<span class="spinner"></span>${label}`;
  try {
    if (act === "delete") {
      if (!confirm(`Delete “${it.name}”?`)) return;
      await api(`/api/items/${it.id}`, { method: "DELETE" });
      state.items = state.items.filter(x => x.id !== it.id); render(); dlg.close(); return;
    }
    let item;
    if (act === "refresh") item = await api(`/api/items/${it.id}/refresh`, { method: "POST" });
    if (act === "use_amazon") item = await api(`/api/items/${it.id}`, { method: "PATCH", body: { use_amazon: true } });
    if (act === "purchased") item = await api(`/api/items/${it.id}`, { method: "PATCH", body: { purchased: !it.purchased } });
    upsert(item); dlg.close();
  } catch (err) { alert(err.message); }
  finally { btn.disabled = false; btn.textContent = label; }
});

// ---- pages: "/" = sign in + list directory, "/u/<username>" = someone's list
function go(path) { history.pushState(null, "", path); route(); }
document.addEventListener("click", e => {
  const a = e.target.closest?.("a[data-nav]");
  if (!a || e.metaKey || e.ctrlKey) return;
  e.preventDefault(); go(a.getAttribute("href"));
});
addEventListener("popstate", route);

function route() {
  if (location.pathname === "/reset") return showReset();
  if (location.pathname === "/join" && new URLSearchParams(location.search).get("group")) {   // a group's link
    const gcode = new URLSearchParams(location.search).get("group");
    history.replaceState(null, "", "/");
    if (state.me) {
      return api("/api/groups/join", { method: "POST", body: { code: gcode } })
        .then(g => { state.flash = `You joined ${g.name}. Everyone in it can see each other's lists now.`; return showLanding(); })
        .catch(x => { state.flash = x.message; return showLanding(); });
    }
    state.pendingGroup = gcode;
    return showLanding().then(async () => {
      showAuthForm("signup"); $("#signupForm").display_name.focus();
      try {
        const g = await api(`/api/groups/link/${encodeURIComponent(gcode)}`);
        const st = $("#signupForm .status"); st.className = "status"; st.hidden = false;
        st.textContent = g.valid ? `You're invited to join “${g.name}”. Make an account (or sign in if you have one) to join.`
                                 : "That group link doesn't work anymore. Ask for a new one.";
        if (g.valid) { $("#inviteField").required = false; $("#inviteField").hidden = true; }
      } catch {}
    });
  }
  if (location.pathname === "/join") {               // invite link: open sign-up with the code filled in
    const code = new URLSearchParams(location.search).get("code") || "";
    history.replaceState(null, "", "/");
    if (state.me) {                                   // already have an account: just connect
      return api("/api/invites/accept", { method: "POST", body: { code } })
        .then(r => { state.flash = `You and ${r.from.display_name} are now connected.`; go(`/u/${r.from.username}`); })
        .catch(x => { state.flash = x.message; go(`/u/${state.me.username}`); });
    }
    return showLanding().then(async () => {
      showAuthForm("signup"); const f = $("#signupForm"); f.invite.value = code; f.display_name.focus();
      try {
        const inv = await api(`/api/invites/check/${encodeURIComponent(code)}`);
        if (inv.valid) {
          if (inv.email && !f.email.value) f.email.value = inv.email;
          $("#signupForm .status").className = "status"; $("#signupForm .status").hidden = false;
          $("#signupForm .status").textContent = `${inv.from || "Someone"} invited you. Make an account to see each other's lists.`;
        }
      } catch {}
    });
  }
  const m = location.pathname.match(/^\/u\/([^/]+)/);
  return m ? showList(decodeURIComponent(m[1])) : showLanding();
}

function showOnly(id) { for (const v of ["landing", "listView", "resetView"]) $("#" + v).hidden = v !== id; }

async function showReset() {
  showOnly("resetView"); setHeader(false); setPage(state.site, state.effect);
  const token = new URLSearchParams(location.search).get("token") || "";
  const ok = token && (await api(`/api/password/reset/${encodeURIComponent(token)}`)).valid;
  $("#resetForm").hidden = !ok; $("#resetBad").hidden = ok;
}
$("#resetForm").addEventListener("submit", async e => {
  e.preventDefault(); const f = e.target, err = $(".status", f);
  const token = new URLSearchParams(location.search).get("token") || "";
  try {
    const r = await api("/api/password/reset", { method: "POST", body: { token, password: f.password.value } });
    state.me = r.user; f.reset(); go(`/u/${r.user.username}`);
  } catch (x) { err.hidden = false; err.textContent = x.message; }
});

function setHeader(onList) {
  const me = state.me, mine = me && state.owner && state.owner.username === me.username;
  $("#listHeader").hidden = !onList;
  $("#allLists").hidden = !onList;
  $("#myListBtn").hidden = !me || mine || !onList;
  if (me) $("#myListBtn").href = `/u/${me.username}`;
  $("#accountBtn").hidden = !me;
  $("#inviteBtn").hidden = !me || !onList;
  $("#shareListBtn").hidden = !mine;
  $("#signInBtn").hidden = !!me || !onList;
}

async function showLanding() {
  loadResetRequests();
  state.owner = null; state.admin = false;
  document.body.classList.remove("admin");
  showOnly("landing");
  setHeader(false);
  setPage(state.site, state.effect);
  $("#authPanel").hidden = !!state.me; $("#signedInPanel").hidden = !state.me;
  const waiting = !state.me && state.signup.existing_items;
  $("#claimNotice").hidden = !waiting;
  if (waiting) $("#claimCount").textContent = `${waiting} ${waiting === 1 ? "item" : "items"}`;
  if (state.me) { $("#whoami").textContent = state.me.display_name; $("#openMine").href = `/u/${state.me.username}`; }
  $("#landingFlash").hidden = !state.flash; if (state.flash) { $("#landingFlash").textContent = state.flash; state.flash = null; }
  $("#guestBrowse").hidden = !!state.me; $("#directory").hidden = !state.me; $("#browseHint").hidden = !state.me;
  if (!state.me) return;
  const users = await api("/api/users");
  // sections: each group, then people you're connected with directly, then (admin) everyone else
  const sections = new Map();
  for (const u of users) for (const v of (u.via.length ? u.via : ["__rest"])) {
    if (!sections.has(v)) sections.set(v, []); sections.get(v).push(u);
  }
  const order = [...sections.keys()].filter(k => k !== "people" && k !== "__rest").sort()
    .concat(sections.has("people") ? ["people"] : [], sections.has("__rest") ? ["__rest"] : []);
  const row = u => `<li><a href="/u/${encodeURIComponent(u.username)}" data-nav><span class="who">${esc(u.display_name)}</span>
        <span class="muted small">${u.items} ${u.items === 1 ? "idea" : "ideas"}</span></a></li>`;
  if (users.length) {
    $("#directory").innerHTML = order.map(k => `<li class="dir-head">${k === "people" ? "Your people" : k === "__rest" ? "Everyone else" : esc(k)}</li>`
      + sections.get(k).map(row).join("")).join("");
    return;
  }
  $("#directory").innerHTML = users.length
    ? users.map(u => `<li><a href="/u/${encodeURIComponent(u.username)}" data-nav><span class="who">${esc(u.display_name)}</span>
        <span class="muted small">${u.items} ${u.items === 1 ? "idea" : "ideas"}</span></a></li>`).join("")
    : `<li class="muted small">No one yet. Open <b>People</b> on your list to add people or make a group.</li>`;
}

async function showList(username) {
  loadResetRequests();
  showOnly("listView"); setStatus("");
  let data;
  try { data = await api(`/api/lists/${encodeURIComponent(username)}`); }
  catch (err) {
    state.items = []; state.owner = null; setHeader(true);
    $("#notFound").hidden = false; $("#grid").innerHTML = ""; $("#empty").hidden = true; $("#listHeader").hidden = true;
    return;
  }
  $("#notFound").hidden = true;
  state.owner = data.owner; state.admin = data.can_edit; state.items = data.items; state.isOwner = data.is_owner;
  const asAdmin = data.can_edit && !data.is_owner;
  $("#adminEditing").hidden = !asAdmin;
  if (asAdmin) $("#adminEditing").textContent = `You're editing ${possessive(data.owner.display_name)} list as the admin. Changes show up on their list.`;
  document.body.classList.toggle("admin", state.admin);
  const title = `${possessive(data.owner.display_name)} Wishlist`;
  setPage(title, data.effect);
  if (state.flash) { setStatus(esc(state.flash)); state.flash = null; }
  else if (data.just_connected) setStatus(`You and ${esc(data.owner.display_name)} are now connected: you'll see each other's lists.`);
  setHeader(true);
  render();
}

async function load() { if (state.owner) await showList(state.owner.username); }

// sign in / create account / forgot password
function showAuthForm(which) {
  for (const f of ["signin", "signup", "forgot"]) $(`#${f}Form`).hidden = f !== which;
  document.querySelectorAll("[data-tab]").forEach(x => x.setAttribute("aria-selected", x.dataset.tab === which));
}
document.querySelectorAll("[data-tab]").forEach(t => t.addEventListener("click", () => showAuthForm(t.dataset.tab)));
$("#claimBtn").addEventListener("click", () => { showAuthForm("signup"); $("#signupForm").display_name.focus(); });
$("#forgotLink").addEventListener("click", e => {
  e.preventDefault(); $("#forgotForm").who.value = $("#signinForm").username.value; showAuthForm("forgot");
});
$("#backToSignin").addEventListener("click", e => { e.preventDefault(); showAuthForm("signin"); });
$("#forgotForm").addEventListener("submit", async e => {
  e.preventDefault(); const f = e.target, st = $(".status", f), btn = $("button", f);
  btn.disabled = true;
  try { const r = await api("/api/password/forgot", { method: "POST", body: { who: f.who.value } });
        st.className = "status"; st.textContent = r.message; }
  catch (x) { st.className = "status error"; st.textContent = x.message; }
  finally { st.hidden = false; btn.disabled = false; }
});
$("#signupForm").birthday.max = new Date().toISOString().slice(0, 10);
async function authSubmit(form, path, body) {
  const err = $(".status", form), btn = $("button", form);
  err.hidden = true; btn.disabled = true;
  try {
    const r = await api(path, { method: "POST", body });
    state.me = r.user;
    if (r.user.must_change_password) { const tmp = form.password.value; form.reset(); return askNewPassword(tmp); }
    form.reset();
    if (state.signup.existing_items) state.signup = (await api("/api/me")).signup;   // the old list is claimed now
    if (state.pendingGroup) {                       // came from a group's link
      const code = state.pendingGroup; state.pendingGroup = null;
      try { const g = await api("/api/groups/join", { method: "POST", body: { code } });
            state.flash = `You joined ${g.name}. Everyone in it can see each other's lists now.`; } catch {}
      return go("/");
    }
    const next = state.next; state.next = null;
    go(next && next.startsWith("/u/") ? next : `/u/${r.user.username}`);
  } catch (e) { err.hidden = false; err.textContent = e.message; }
  finally { btn.disabled = false; }
}
$("#signinForm").addEventListener("submit", e => {
  e.preventDefault(); const f = e.target;
  authSubmit(f, "/api/login", { username: f.username.value, password: f.password.value });
});
$("#signupForm").addEventListener("submit", e => {
  e.preventDefault(); const f = e.target;
  authSubmit(f, "/api/signup", { username: f.username.value, display_name: f.display_name.value,
                                 password: f.password.value, invite: f.invite.value, group: state.pendingGroup || "",
                                 email: f.email.value, birthday: f.birthday.value });
});

// ---- fill in by hand when a site can't be read (Etsy and others block automatic reading)
async function shrinkPhoto(file, max = 1400) {
  // Phone photos are huge; shrink to a reasonable JPEG before sending. Falls back to the original file.
  try {
    const bmp = await createImageBitmap(file);
    const scale = Math.min(1, max / Math.max(bmp.width, bmp.height));
    const c = Object.assign(document.createElement("canvas"), { width: Math.round(bmp.width * scale), height: Math.round(bmp.height * scale) });
    c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
    return await new Promise(r => c.toBlob(b => r(b || file), "image/jpeg", 0.85));
  } catch { return file; }
}
async function uploadPhoto(itemId, file) {
  const blob = await shrinkPhoto(file);
  const r = await fetch(`/api/items/${itemId}/image`, { method: "POST", body: blob, credentials: "same-origin",
                                                         headers: { "Content-Type": blob.type || "image/jpeg" } });
  if (!r.ok) { let m = "Couldn't upload the photo"; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
  return r.json();
}

let manualItem = null, manualFile = null;
function openManual(item) {
  manualItem = item; manualFile = null;
  const f = $("#manualForm"); f.reset(); $(".status", f).hidden = true;
  f.name.value = item.name || ""; f.price.value = item.price ?? "";
  const store = item.store || "This store";
  const blocked = /etsy/i.test(store) || item.read_error;
  $("#manualWhy").textContent = blocked
    ? `${store.replace(/^www\./, "")} doesn't let us read this page automatically. Copy what you see on the page.`
    : `We couldn't find a price on that page. Fill in what you see there.`;
  $("#manualPreview").hidden = !item.image; if (item.image) $("#manualPreview").src = item.image;
  $("#manualPhotoBtn").textContent = item.image ? "📷 Change photo" : "📷 Add a photo (optional)";
  $("#manualDlg").showModal();
  (f.name.value ? f.price : f.name).focus();
}
$("#manualPhotoBtn").addEventListener("click", () => $("#manualPhoto").click());
$("#manualPhoto").addEventListener("change", e => {
  manualFile = e.target.files[0] || null;
  if (manualFile) { $("#manualPreview").src = URL.createObjectURL(manualFile); $("#manualPreview").hidden = false;
                    $("#manualPhotoBtn").textContent = "📷 Change photo"; }
});
$("#manualCancel").addEventListener("click", async () => {
  await api(`/api/items/${manualItem.id}`, { method: "DELETE" });
  state.items = state.items.filter(x => x.id !== manualItem.id); render(); $("#manualDlg").close();
  setStatus("Not added.");
});
$("#manualDlg").addEventListener("cancel", e => { e.preventDefault(); $("#manualCancel").click(); });
$("#manualForm").addEventListener("submit", async e => {
  e.preventDefault(); const f = e.target, err = $(".status", f), btn = $("#manualSave");
  btn.disabled = true; err.hidden = true;
  try {
    const body = { name: f.name.value.trim() };
    if (f.price.value !== "") body.price = Number(f.price.value);
    let item = await api(`/api/items/${manualItem.id}`, { method: "PATCH", body });
    if (manualFile) item = await uploadPhoto(manualItem.id, manualFile);
    upsert(item); $("#manualDlg").close();
    setStatus(`Added “${esc(item.name)}”.`);
  } catch (x) { err.hidden = false; err.textContent = x.message; }
  finally { btn.disabled = false; }
});

$("#editPhotoBtn").addEventListener("click", () => $("#editPhoto").click());
$("#editPhoto").addEventListener("change", async e => {
  const file = e.target.files[0]; if (!file) return;
  const btn = $("#editPhotoBtn"); btn.disabled = true; btn.textContent = "Uploading…";
  try { const item = await uploadPhoto(state.editing.id, file); upsert(item); state.editing = item;
        form.image.value = item.image || ""; btn.textContent = "✓ Photo updated"; }
  catch (x) { alert(x.message); btn.textContent = "📷 Upload a photo"; }
  finally { btn.disabled = false; e.target.value = ""; }
});

// ---- groups
async function loadGroups() {
  const gs = await api("/api/groups");
  $("#groupList").innerHTML = gs.length ? gs.map(g => `<li><a href="#" data-group="${g.id}"><b>${esc(g.name)}</b></a>
      <span class="muted small">${g.members} ${g.members === 1 ? "member" : "members"}${g.is_member ? "" : " · you're not in it"}</span>
      <button type="button" class="ghost small-btn" data-group="${g.id}">Open</button></li>`).join("")
    : `<li class="muted small">You're not in any groups yet.</li>`;
}
$("#newGroupForm").addEventListener("submit", async e => {
  e.preventDefault(); const f = e.target;
  try { const g = await api("/api/groups", { method: "POST", body: { name: f.name.value } }); f.reset(); openGroup(g.id); }
  catch (x) { alert(x.message); }
});
$("#groupList").addEventListener("click", e => {
  const id = e.target.closest("[data-group]")?.dataset.group;
  if (id) { e.preventDefault(); openGroup(+id); }
});
const groupLink = code => `${location.origin}/join?group=${encodeURIComponent(code)}`;
let currentGroup = null;
async function openGroup(id) {
  $("#inviteDlg").close(); $("#groupNewInvite").hidden = true; $("#groupStatus").hidden = true; $("#groupInviteForm").reset();
  await renderGroup(await api(`/api/groups/${id}`));
  $("#groupDlg").showModal();
}
async function renderGroup(g) {
  currentGroup = g;
  $("#groupName").textContent = g.name;
  $("#groupMeta").textContent = `${g.members.length} ${g.members.length === 1 ? "member" : "members"}` + (g.created_by ? ` · made by ${g.created_by}` : "");
  $("#groupLinkText").textContent = groupLink(g.code);
  $("#groupShare").hidden = !navigator.share;
  $("#groupMembers").innerHTML = g.members.map(m => `<li><a href="/u/${encodeURIComponent(m.username)}" data-nav>${esc(m.display_name)}</a>
      <span class="muted small">${m.me ? "you" : `${m.items} ${m.items === 1 ? "idea" : "ideas"}`}</span>
      ${g.can_manage && !m.me ? `<button type="button" class="ghost small-btn" data-kick="${esc(m.username)}" data-name="${esc(m.display_name)}">Remove</button>` : ""}</li>`).join("");
  for (const id of ["#groupRename", "#groupReset", "#groupDelete"]) $(id).hidden = !g.can_manage;
  $("#groupLeave").hidden = !g.is_member;
}
const groupDo = async (fn) => { try { await fn(); } catch (x) { const st = $("#groupStatus"); st.className = "status error"; st.textContent = x.message; st.hidden = false; } };
$("#groupInviteForm").addEventListener("submit", e => groupDo(async () => {
  e.preventDefault(); const f = e.target, email = f.email.value.trim(), st = $("#groupStatus");
  const r = await api(`/api/groups/${currentGroup.id}/invite`, { method: "POST", body: { email } });
  $("#groupNewInvite").hidden = true; f.reset();
  if (r.added) { st.className = "status"; st.textContent = `✓ ${r.added.map(p => p.display_name).join(", ")} joined the group.`; st.hidden = false;
                 await renderGroup(await api(`/api/groups/${currentGroup.id}`)); }
  else { $("#groupNewInviteFor").textContent = `${email} doesn't have an account yet. Send them this link: it joins them to ${currentGroup.name} when they sign up.`;
         $("#groupNewInviteLink").textContent = inviteLink(r.invite.code); $("#groupNewInvite").hidden = false; }
}));
$("#groupShare").addEventListener("click", async () => {
  try { await navigator.share({ title: `Join ${currentGroup.name}`, url: groupLink(currentGroup.code),
                                text: `Join "${currentGroup.name}" on our wishlist site so we can all see each other's lists!` }); } catch {}
});
$("#groupCopy").addEventListener("click", async () => {
  const st = $("#groupStatus");
  try { await navigator.clipboard.writeText(groupLink(currentGroup.code)); st.textContent = "Link copied."; }
  catch { st.textContent = "Couldn't copy automatically. Press and hold the link above to copy it."; }
  st.className = "status"; st.hidden = false;
});
$("#groupMembers").addEventListener("click", e => {
  const u = e.target.dataset?.kick;
  if (u) return groupDo(async () => {
    if (!confirm(`Remove ${e.target.dataset.name} from ${currentGroup.name}?`)) return;
    await renderGroup(await api(`/api/groups/${currentGroup.id}/members/${encodeURIComponent(u)}`, { method: "DELETE" }));
  });
  if (e.target.closest("a[data-nav]")) $("#groupDlg").close();
});
$("#groupRename").addEventListener("click", () => groupDo(async () => {
  const name = prompt("New name for the group:", currentGroup.name);
  if (name && name.trim()) await renderGroup(await api(`/api/groups/${currentGroup.id}`, { method: "PATCH", body: { name } }));
}));
$("#groupReset").addEventListener("click", () => groupDo(async () => {
  if (!confirm("Make a new link? The old link will stop working. People already in the group stay in it.")) return;
  await renderGroup(await api(`/api/groups/${currentGroup.id}/reset-link`, { method: "POST" }));
}));
$("#groupLeave").addEventListener("click", () => groupDo(async () => {
  if (!confirm(`Leave ${currentGroup.name}? You'll stop seeing each other's lists unless you're connected another way.`)) return;
  await api(`/api/groups/${currentGroup.id}/leave`, { method: "POST" }); $("#groupDlg").close(); openInvites();
}));
$("#groupDelete").addEventListener("click", () => groupDo(async () => {
  if (!confirm(`Delete ${currentGroup.name}? Everyone is taken out of the group. Their lists aren't touched.`)) return;
  await api(`/api/groups/${currentGroup.id}`, { method: "DELETE" }); $("#groupDlg").close(); openInvites();
}));
$("#groupBack").addEventListener("click", () => { $("#groupDlg").close(); openInvites(); });

// ---- share my list (view-only link, no account needed)
const myListLink = () => `${location.origin}/u/${encodeURIComponent(state.me.username)}`;
$("#shareListBtn").addEventListener("click", () => {
  $("#shareLinkText").textContent = myListLink(); $("#shareStatus").hidden = true;
  $("#shareNative").hidden = !navigator.share; $("#shareDlg").showModal();
});
$("#shareNative").addEventListener("click", async () => {
  try { await navigator.share({ title: `${possessive(state.me.display_name)} Wishlist`, url: myListLink(),
                                text: "Here's my wishlist!" }); } catch {}
});
$("#shareCopy").addEventListener("click", async () => {
  const st = $("#shareStatus");
  try { await navigator.clipboard.writeText(myListLink()); st.textContent = "Link copied."; }
  catch { st.textContent = "Couldn't copy automatically. Press and hold the link above to copy it."; }
  st.className = "status"; st.hidden = false;
});

// ---- "I'm getting this"
document.addEventListener("click", async e => {
  const c = e.target.closest?.("[data-claim], [data-unclaim]");
  if (!c) return;
  if (!state.me) return $("#claimSignInDlg").showModal();
  const id = c.dataset.claim || c.dataset.unclaim, it = state.items.find(x => x.id == id);
  c.disabled = true;
  try {
    const r = await api(`/api/items/${id}/claim`, { method: c.dataset.claim ? "POST" : "DELETE" });
    it.claim = r.claim; render();
  } catch (x) { alert(x.message); load(); }
});
$("#claimSignIn").addEventListener("click", () => { $("#claimSignInDlg").close(); state.next = location.pathname; go("/"); });
$("#claimSignUp").addEventListener("click", () => {
  $("#claimSignInDlg").close(); state.next = location.pathname; go("/"); showAuthForm("signup");
});

// ---- import an Amazon wish list
let importData = null;
function importReset() {
  importData = null;
  $("#importStep1").reset(); $("#importStep1").hidden = false; $("#importStep2").hidden = true;
  document.querySelectorAll("#importDlg .status").forEach(x => x.hidden = true);
  $("#importClose").hidden = false;
}
$("#importLink").addEventListener("click", e => { e.preventDefault(); importReset(); $("#importDlg").showModal(); });
function importChosen() {
  return [...document.querySelectorAll("#importItems input[data-i]:checked")].map(x => importData.items[+x.dataset.i]);
}
function importButtonLabel() {
  const n = importChosen().length;
  $("#importGo").textContent = n ? `Import ${n} ${n === 1 ? "item" : "items"}` : "Import";
  $("#importGo").disabled = !n;
}
$("#importStep1").addEventListener("submit", async e => {
  e.preventDefault(); const f = e.target, st = $(".status", f), btn = $("#importRead");
  btn.disabled = true; st.className = "status"; st.innerHTML = `<span class="spinner"></span>Reading your list… (big lists take a little while)`; st.hidden = false;
  try {
    importData = await api("/api/import/amazon/preview", { method: "POST", body: { url: f.url.value, list: state.owner?.username } });
    const fresh = importData.items.filter(i => !i.already).length;
    $("#importListName").textContent = importData.list_name || "Your wish list";
    $("#importCount").textContent = `· ${importData.items.length} items` + (fresh < importData.items.length ? `, ${importData.items.length - fresh} already on your list` : "");
    $("#importItems").innerHTML = importData.items.map((it, i) => `
      <li class="${it.already ? "already" : ""}"><label>
        <input type="checkbox" data-i="${i}" ${it.already ? "disabled" : "checked"}>
        ${it.image ? `<img src="${esc(it.image)}" alt="" loading="lazy" referrerpolicy="no-referrer"
            onerror="this.replaceWith(Object.assign(document.createElement('span'),{className:'noimg-sm',textContent:'🎁'}))">`
          : `<span class="noimg-sm">🎁</span>`}
        <span class="imp-text"><span class="imp-name">${esc(it.name || it.asin)}</span>
          <span class="muted small">${it.already ? "Already on your list" : it.price ? money(it.price) : "No price shown"}</span></span>
      </label></li>`).join("");
    $("#importAll").checked = fresh > 0; $("#importAll").disabled = !fresh;
    f.hidden = true; $("#importStep2").hidden = false; $("#importClose").hidden = true; st.hidden = true;
    importButtonLabel();
  } catch (x) { st.className = "status error"; st.textContent = x.message; }
  finally { btn.disabled = false; }
});
$("#importItems").addEventListener("change", importButtonLabel);
$("#importAll").addEventListener("change", e => {
  document.querySelectorAll("#importItems input[data-i]:not(:disabled)").forEach(x => x.checked = e.target.checked);
  importButtonLabel();
});
$("#importBack").addEventListener("click", importReset);
$("#importGo").addEventListener("click", async () => {
  const picked = importChosen(), st = $("#importStep2 .status"), btn = $("#importGo");
  btn.disabled = true; st.className = "status"; st.innerHTML = `<span class="spinner"></span>Adding…`; st.hidden = false;
  try {
    const r = await api("/api/import/amazon", { method: "POST", body: {
      items: picked.map(({ asin, name, price, image }) => ({ asin, name, price, image })),
      host: importData.host, list: state.owner?.username } });
    $("#importDlg").close();
    await load();
    setStatus(`Imported ${r.added} ${r.added === 1 ? "item" : "items"} from Amazon.` +
              (r.skipped ? ` ${r.skipped} skipped (already on the list).` : "") + " Pictures will fill in over the next minute.");
  } catch (x) { st.className = "status error"; st.textContent = x.message; btn.disabled = false; }
});

// temporary password from the admin -> must pick a new one before doing anything else
function askNewPassword(current = "") {
  const d = $("#mustChangeDlg"), f = $("#mustChangeForm");
  f.reset(); f.current.value = current; $(".status", f).hidden = true;
  d.showModal(); (current ? f.new : f.current).focus();
}
$("#mustChangeDlg").addEventListener("cancel", e => e.preventDefault());   // can't be closed with Esc
$("#mustChangeForm").addEventListener("submit", async e => {
  e.preventDefault(); const f = e.target, err = $(".status", f);
  try {
    await api("/api/account/password", { method: "POST", body: { current: f.current.value, new: f.new.value } });
    state.me.must_change_password = false; $("#mustChangeDlg").close(); go(`/u/${state.me.username}`);
  } catch (x) { err.hidden = false; err.textContent = x.message; }
});

// admin: password reset requests
async function loadResetRequests() {
  const box = $("#adminNotice");
  if (!state.me?.is_admin || state.me.must_change_password) { box.hidden = true; return; }
  if (box.querySelector(".temp-pw")) { box.hidden = false; return; }   // keep a just-made password on screen until "Done"
  let reqs = [];
  try { reqs = await api("/api/admin/reset-requests"); } catch { }
  box.hidden = !reqs.length;
  if (!reqs.length) { $("#resetRequests").innerHTML = ""; return; }
  $("#resetRequests").innerHTML = reqs.map(r => `<li data-req="${r.id}">
      <span><b>${esc(r.display_name)}</b> <span class="muted small">(${esc(r.username)}) asked ${ago(r.requested_at)}</span></span>
      <span class="row-btns"><button type="button" data-grant="${r.id}">Make temporary password</button>
      <button type="button" class="ghost" data-dismiss="${r.id}">Dismiss</button></span></li>`).join("");
}
$("#resetRequests").addEventListener("click", async e => {
  const li = e.target.closest("li");
  if (e.target.dataset.grant) {
    if (!confirm("Make a temporary password? Their current password will stop working.")) return;
    const r = await api(`/api/admin/reset-requests/${e.target.dataset.grant}/grant`, { method: "POST" });
    li.innerHTML = `<div class="temp-pw"><span>Temporary password for <b>${esc(r.display_name)}</b> (username <b>${esc(r.username)}</b>):</span>
      <code>${esc(r.temp_password)}</code>
      <span class="muted small">Send it to them. They'll pick a new password when they sign in. This is the only time it's shown.</span>
      <span class="row-btns">${navigator.share ? `<button type="button" data-share>Share</button>` : ""}
      <button type="button" class="ghost" data-copy>Copy</button><button type="button" class="ghost" data-done>Done</button></span></div>`;
    li.dataset.msg = `Your wishlist password was reset. Sign in at ${location.origin} as ${r.username} with the temporary password ${r.temp_password}, then choose a new one.`;
    li.dataset.pw = r.temp_password;
  } else if (e.target.dataset.dismiss) {
    await api(`/api/admin/reset-requests/${e.target.dataset.dismiss}/dismiss`, { method: "POST" });
    li.remove(); loadResetRequests();
  } else if ("share" in e.target.dataset) {
    try { await navigator.share({ text: li.dataset.msg }); } catch {}
  } else if ("copy" in e.target.dataset) {
    try { await navigator.clipboard.writeText(li.dataset.msg); e.target.textContent = "Copied"; } catch { e.target.textContent = "Press and hold to copy"; }
  } else if ("done" in e.target.dataset) {
    li.remove(); loadResetRequests();
  }
});

// people: add by email, invite links, remove. The admin manages whoever's list is on screen.
const peopleFor = () => state.me?.is_admin && state.owner && !state.isOwner ? state.owner.username : null;
const forQ = () => peopleFor() ? `?list=${encodeURIComponent(peopleFor())}` : "";
async function openInvites() {
  $("#newInvite").hidden = true; $("#inviteStatus").hidden = true; $("#addPersonForm").reset();
  $("#makeInvite").hidden = !state.signup.open;
  $("#inviteDlg").showModal(); await loadInvites();
}
async function loadInvites() {
  const r = await api(`/api/people${forQ()}`), other = peopleFor();
  $("#peopleTitle").textContent = other ? `${possessive(r.owner.display_name)} people` : "People";
  $("#peopleIntro").textContent = other
    ? `As the admin you can choose who ${r.owner.display_name} and their people see. Pick an account, or add someone by email.`
    : "You and your people see each other's lists. Add someone by email: if they already have an account you're connected right away, otherwise you'll get an invite link to send them.";
  $("#peopleHeading").textContent = other ? `${possessive(r.owner.display_name)} people` : "Your people";
  const af = $("#adminAddForm"); af.hidden = !r.others || !r.others.length;
  if (r.others) af.username.innerHTML = `<option value="">Add an existing account…</option>` +
    r.others.map(u => `<option value="${esc(u.username)}">${esc(u.display_name)} (${esc(u.username)})</option>`).join("");
  $("#peopleList").innerHTML = r.people.length
    ? r.people.map(p => `<li><a href="/u/${encodeURIComponent(p.username)}" data-nav>${esc(p.display_name)}</a>
        <span class="muted small">${p.items} ${p.items === 1 ? "idea" : "ideas"}</span>
        <button type="button" class="ghost small-btn" data-remove="${esc(p.username)}" data-name="${esc(p.display_name)}">Remove</button></li>`).join("")
    : `<li class="muted small">No one yet. Add someone above, or open a list link someone sent you.</li>`;
  $("#groupsSection").hidden = !!other;
  if (!other) loadGroups();
  $("#invitesHeading").hidden = !r.invites.length;
  $("#inviteList").innerHTML = r.invites.map(i => `<li><code>${esc(i.code)}</code>
      <span class="muted small">${i.email ? esc(i.email) + " · " : ""}expires ${new Date(i.expires_at).toLocaleDateString()}</span>
      <button type="button" class="ghost small-btn" data-cancel="${esc(i.code)}">Cancel</button></li>`).join("");
}
const inviteLink = code => `${location.origin}/join?code=${encodeURIComponent(code)}`;
function showInvite(inv, email) {
  state.lastInvite = inv.code;
  const forWho = peopleFor() ? ` It connects them to ${state.owner.display_name}.` : "";
  $("#newInviteFor").textContent = (email ? `${email} doesn't have an account yet. Send them this invite.` : "Send this invite.") + forWho;
  $("#inviteCode").textContent = inv.code; $("#inviteLinkText").textContent = inviteLink(inv.code);
  $("#newInvite").hidden = false; $("#shareInvite").hidden = !navigator.share;
}
$("#inviteBtn").addEventListener("click", openInvites);
$("#inviteBtn2").addEventListener("click", openInvites);
$("#addPersonForm").addEventListener("submit", async e => {
  e.preventDefault(); const f = e.target, st = $("#inviteStatus"), email = f.email.value.trim();
  st.hidden = true; $("#newInvite").hidden = true;
  try {
    const r = await api("/api/people", { method: "POST", body: { email, list: peopleFor() } });
    if (r.added) { st.className = "status"; st.textContent = `✓ Connected with ${r.added.map(p => p.display_name).join(", ")}.`; st.hidden = false; }
    else showInvite(r.invite, email);
    f.reset(); await loadInvites();
  } catch (x) { st.className = "status error"; st.textContent = x.message; st.hidden = false; }
});
$("#makeInvite").addEventListener("click", async e => {
  e.preventDefault(); const st = $("#inviteStatus"); st.hidden = true;
  try { showInvite(await api(`/api/invites${forQ()}`, { method: "POST" })); await loadInvites(); }
  catch (x) { st.className = "status error"; st.textContent = x.message; st.hidden = false; }
});
$("#shareInvite").addEventListener("click", async () => {
  const code = state.lastInvite;
  try {
    await navigator.share({ title: "Join my wishlist", url: inviteLink(code),
      text: `Join me on our wishlist site so we can see each other's lists! Your invite code is ${code}.` });
  } catch {}
});
$("#copyInvite").addEventListener("click", async () => {
  const st = $("#inviteStatus");
  try { await navigator.clipboard.writeText(inviteLink(state.lastInvite)); st.textContent = "Link copied."; }
  catch { st.textContent = "Couldn't copy automatically. Press and hold the link above to copy it."; }
  st.className = "status"; st.hidden = false;
});
$("#inviteList").addEventListener("click", async e => {
  const code = e.target.dataset?.cancel;
  if (!code) return;
  await api(`/api/invites/${encodeURIComponent(code)}${forQ()}`, { method: "DELETE" });
  if (code === state.lastInvite) $("#newInvite").hidden = true;
  loadInvites();
});
$("#adminAddForm").addEventListener("submit", async e => {
  e.preventDefault(); const u = e.target.username.value, st = $("#inviteStatus");
  if (!u) return;
  try {
    const r = await api("/api/people", { method: "POST", body: { username: u, list: peopleFor() } });
    st.className = "status"; st.textContent = `✓ Connected with ${r.added[0].display_name}.`; st.hidden = false;
    await loadInvites();
  } catch (x) { st.className = "status error"; st.textContent = x.message; st.hidden = false; }
});
$("#peopleList").addEventListener("click", async e => {
  const u = e.target.dataset?.remove;
  if (u) {
    const who = peopleFor() ? `${state.owner.display_name} and ${e.target.dataset.name}` : `You and ${e.target.dataset.name}`;
    if (!confirm(`Remove ${e.target.dataset.name}? ${who} will stop seeing each other's lists. They can be added again later.`)) return;
    await api(`/api/people/${encodeURIComponent(u)}${forQ()}`, { method: "DELETE" });
    return loadInvites();
  }
  if (e.target.closest("a[data-nav]")) $("#inviteDlg").close();
});

// account dialog
$("#accountBtn").addEventListener("click", () => {
  const f = $("#accountForm"), me = state.me; f.reset(); $(".status", f).hidden = true; $("details.pw", f).open = false;
  f.display_name.value = me.display_name; f.email.value = me.email || ""; f.birthday.value = me.birthday || "";
  f.birthday.max = new Date().toISOString().slice(0, 10);
  $("#acctLink").href = `/u/${me.username}`; $("#acctLink").textContent = `${location.origin}/u/${me.username}`;
  $("#accountDlg").showModal();
});
$("#acctLink").addEventListener("click", () => $("#accountDlg").close());
$("#accountForm").addEventListener("submit", async e => {
  e.preventDefault(); const f = e.target, st = $(".status", f), me = state.me, done = [];
  try {
    const profile = { display_name: f.display_name.value, email: f.email.value, birthday: f.birthday.value };
    if (profile.display_name !== me.display_name || profile.email !== (me.email || "") || profile.birthday !== (me.birthday || "")) {
      state.me = (await api("/api/account", { method: "PATCH", body: profile })).user; done.push("Details saved.");
    }
    if (f.new.value) {
      await api("/api/account/password", { method: "POST", body: { current: f.current.value, new: f.new.value } });
      f.current.value = f.new.value = ""; done.push("Password changed; other devices were signed out.");
    }
    st.className = "status"; st.textContent = done.join(" ") || "Nothing to change."; st.hidden = false;
    if (done.length && state.owner) showList(state.owner.username);   // refresh name / birthday confetti
  } catch (err) { st.className = "status error"; st.textContent = err.message; st.hidden = false; }
});
$("#signOutBtn").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST" }); state.me = null; showAuthForm("signin"); $("#adminNotice").hidden = true; $("#resetRequests").innerHTML = ""; $("#accountDlg").close(); go("/");
});

$("#refreshAll").addEventListener("click", async () => {
  const r = await api(`/api/refresh-all?list=${encodeURIComponent(state.owner?.username || "")}`, { method: "POST" });
  setStatus(r.message + ". Reload in a few minutes to see updates.");
});
$("#saleOnly").addEventListener("change", render);
$("#sort").addEventListener("change", render);

// ---- falling decorations: the server says "snow", "confetti" or nothing (?effect=snow|confetti|none previews)
const CONFETTI_COLOURS = ["#ff79c6", "#bd93f9", "#8be9fd", "#50fa7b", "#f1fa8c", "#ffb86c", "#ff5555"];
function setPage(title, effect) {
  if (title != null) { $("#title").textContent = title; document.title = title; }
  const preview = new URLSearchParams(location.search).get("effect");
  if (preview) effect = preview === "none" ? null : preview;
  let fx = $(".fx");
  if (fx && fx.dataset.kind === effect) return;
  fx?.remove();
  if (effect !== "snow" && effect !== "confetti") return;
  fx = Object.assign(document.createElement("div"), { className: `fx ${effect}` });
  fx.dataset.kind = effect; fx.setAttribute("aria-hidden", "true");
  const n = effect === "snow" ? 18 : 28;
  for (let i = 0; i < n; i++) {
    const p = document.createElement("i");
    p.style.left = `${Math.random() * 100}%`;
    p.style.animationDuration = `${(effect === "snow" ? 9 : 6) + Math.random() * (effect === "snow" ? 12 : 7)}s`;
    p.style.animationDelay = `${-Math.random() * 20}s`;
    if (effect === "snow") { p.textContent = "❄\uFE0E"; p.style.fontSize = `${8 + Math.random() * 10}px`; }
    else { p.style.background = CONFETTI_COLOURS[i % CONFETTI_COLOURS.length];
           const w = 6 + Math.random() * 5; p.style.width = `${w}px`; p.style.height = `${w * 1.6}px`; }
    fx.appendChild(p);
  }
  document.body.appendChild(fx);
}

async function init() {
  const me = await api("/api/me");
  state.me = me.user; state.site = me.title; state.effect = me.effect;
  $("#signupTab").hidden = !me.signup.open;
  state.signup = me.signup;
  if (me.user?.must_change_password) { await route(); return askNewPassword(); }
  $("#inviteField").hidden = !me.signup.invite_required; $("#inviteField").required = me.signup.invite_required;

  state.emailReset = me.email_reset;
  await route();
}
init();
