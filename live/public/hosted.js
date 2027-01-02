/**
 * Agent Snappy 95 — hosted-mode browser helper.
 * - In hosted mode, attaches the Clerk session token (or a saved bearer token) to /api requests.
 * - Shows a Win95 "Approve print" / "Reject" dialog when a turn returns a pending print approval.
 * Does nothing on self-hosted installs (hosted_mode false).
 */
(function () {
  "use strict";
  var nativeFetch = window.fetch.bind(window);
  var state = { hosted: false, clerk: false, ready: null };

  function storedBearer() {
    try { return sessionStorage.getItem("snappy_hosted_bearer") || ""; } catch (e) { return ""; }
  }

  async function clerkToken() {
    try {
      if (window.Clerk && window.Clerk.session) return (await window.Clerk.session.getToken()) || "";
    } catch (e) {}
    return "";
  }

  function loadClerkJs(pk) {
    return new Promise(function (resolve) {
      if (window.Clerk) return resolve();
      var domain = "";
      try { domain = atob(pk.split("_")[2] || "").replace(/\$$/, ""); } catch (e) {}
      if (!/^[a-z0-9.-]+$/i.test(domain)) return resolve();
      var s = document.createElement("script");
      s.src = "https://" + domain + "/npm/@clerk/clerk-js@5/dist/clerk.browser.js";
      s.async = true;
      s.crossOrigin = "anonymous";
      s.setAttribute("data-clerk-publishable-key", pk);
      s.onload = async function () { try { await window.Clerk.load(); } catch (e) {} resolve(); };
      s.onerror = function () { resolve(); };
      document.head.appendChild(s);
    });
  }

  state.ready = (async function () {
    try {
      var cfg = await (await nativeFetch("/api/hosted/auth-config", { cache: "no-store" })).json();
      state.hosted = Boolean(cfg && cfg.hosted_mode);
      state.clerk = Boolean(cfg && cfg.clerk_enabled);
      if (state.hosted && state.clerk && cfg.clerk_publishable_key) await loadClerkJs(cfg.clerk_publishable_key);
    } catch (e) {}
  })();

  function isApi(url) {
    try { return new URL(url, location.href).pathname.indexOf("/api/") === 0 && new URL(url, location.href).origin === location.origin; } catch (e) { return false; }
  }

  async function authedFetch(input, init) {
    var url = typeof input === "string" ? input : (input && input.url) || "";
    if (!isApi(url)) return nativeFetch(input, init);
    await state.ready;
    if (!state.hosted) return nativeFetch(input, init);
    var headers = new Headers((init && init.headers) || (typeof input !== "string" && input && input.headers) || {});
    if (!headers.has("Authorization")) {
      var tok = state.clerk ? await clerkToken() : "";
      if (!tok) tok = storedBearer();
      if (tok) headers.set("Authorization", "Bearer " + tok);
    }
    var opts = Object.assign({}, init || {}, { headers: headers, credentials: "same-origin" });
    var res = await nativeFetch(input, opts);
    if (res.status === 401 && state.clerk && !storedBearer()) showSignInHint();
    inspectForApproval(res);
    return res;
  }
  window.fetch = authedFetch;

  function showSignInHint() {
    if (document.getElementById("snappy-signin-hint")) return;
    var a = document.createElement("a");
    a.id = "snappy-signin-hint";
    a.href = "/hosted-sign-in.html";
    a.textContent = "Sign in to use Hosted Snappy";
    a.style.cssText = "position:fixed;top:8px;right:8px;z-index:9999;background:#c0c0c0;border:2px solid;border-color:#fff #404040 #404040 #fff;padding:6px 10px;color:#000080;font:700 13px Tahoma,Verdana,sans-serif";
    document.body.appendChild(a);
  }

  function inspectForApproval(res) {
    var ct = res.headers.get("content-type") || "";
    if (!res.ok || ct.indexOf("application/json") < 0) return;
    res.clone().json().then(function (data) {
      if (data && data.pending_approval && data.pending_approval.approval_token) showApprovalDialog(data.pending_approval);
    }).catch(function () {});
  }

  function el(tag, text, css) {
    var e = document.createElement(tag);
    if (text != null) e.textContent = text;
    if (css) e.style.cssText = css;
    return e;
  }

  function showApprovalDialog(p) {
    var old = document.getElementById("snappy-approve-dialog");
    if (old) old.remove();
    var back = el("div", null, "position:fixed;inset:0;background:rgba(0,0,0,.35);z-index:10000;display:grid;place-items:center;padding:16px");
    back.id = "snappy-approve-dialog";
    back.setAttribute("role", "dialog");
    back.setAttribute("aria-modal", "true");
    back.setAttribute("aria-labelledby", "snappy-approve-title");
    var win = el("div", null, "width:min(420px,100%);background:#c0c0c0;border:2px solid;border-color:#fff #404040 #404040 #fff;box-shadow:2px 2px 0 #000;font:13px Tahoma,Verdana,sans-serif;color:#000");
    var bar = el("div", null, "background:linear-gradient(90deg,#000080,#1084d0);color:#fff;padding:4px 8px;font-weight:700;display:flex;justify-content:space-between");
    var title = el("span", "Approve print");
    title.id = "snappy-approve-title";
    bar.appendChild(title);
    win.appendChild(bar);
    var body = el("div", null, "padding:14px;display:grid;gap:8px");
    body.appendChild(el("p", "Snappy will only start this print after you approve it.", "margin:0"));
    var details = el("div", null, "background:#fff;border:2px solid;border-color:#808080 #fff #fff #808080;padding:8px;display:grid;gap:3px");
    details.appendChild(el("div", "Design: " + (p.plate_label || p.revision || "current design")));
    if (p.revision) details.appendChild(el("div", "Revision: " + p.revision));
    if (p.estimated_time) details.appendChild(el("div", "Estimated time: " + p.estimated_time));
    if (p.total_filament_g != null) details.appendChild(el("div", "Filament: " + p.total_filament_g + " g"));
    details.appendChild(el("div", "Confirmation code: " + (p.approval_code || ""), "font-weight:700;letter-spacing:1px"));
    body.appendChild(details);
    body.appendChild(el("p", "Check that the bed is clear and the right filament is loaded.", "margin:0"));
    var status = el("div", "", "min-height:16px");
    status.setAttribute("role", "status");
    body.appendChild(status);
    var row = el("div", null, "display:flex;gap:8px;justify-content:flex-end");
    var btnCss = "font:700 13px Tahoma,Verdana,sans-serif;background:#c0c0c0;border:2px solid;border-color:#fff #404040 #404040 #fff;padding:5px 16px;cursor:pointer;min-width:90px";
    var reject = el("button", "Reject");
    reject.type = "button";
    reject.style.cssText = btnCss;
    var approve = el("button", "Approve print");
    approve.type = "button";
    approve.style.cssText = btnCss;
    row.appendChild(approve);
    row.appendChild(reject);
    body.appendChild(row);
    win.appendChild(body);
    back.appendChild(win);
    document.body.appendChild(back);
    approve.focus();

    function payload() {
      return JSON.stringify({
        approval_token: p.approval_token,
        approval_code: p.approval_code || "",
        session_id: p.session_id || "",
        revision: p.revision || "",
        gcode_sha256: p.gcode_sha256 || "",
      });
    }
    function done(msg) {
      approve.disabled = true;
      reject.disabled = true;
      status.textContent = msg;
      setTimeout(function () { back.remove(); }, 2500);
    }
    approve.onclick = async function () {
      approve.disabled = true;
      reject.disabled = true;
      status.textContent = "Sending to the printer…";
      try {
        var r = await authedFetch("/api/print/approve", { method: "POST", headers: { "Content-Type": "application/json" }, body: payload() });
        var d = await r.json().catch(function () { return {}; });
        if (r.ok && d.ok) done(d.dispatch && d.dispatch.status === "u1-print-started" ? "Print started." : "Approved.");
        else { status.textContent = d.reason || d.error || "Could not start the print."; reject.disabled = false; }
      } catch (e) {
        status.textContent = "Could not reach Snappy.";
        approve.disabled = false;
        reject.disabled = false;
      }
    };
    reject.onclick = async function () {
      approve.disabled = true;
      reject.disabled = true;
      try {
        var r = await authedFetch("/api/print/reject", { method: "POST", headers: { "Content-Type": "application/json" }, body: payload() });
        var d = await r.json().catch(function () { return {}; });
        done(r.ok && d.ok ? "Print rejected. Nothing was sent to the printer." : (d.reason || "Could not reject."));
      } catch (e) {
        status.textContent = "Could not reach Snappy.";
        approve.disabled = false;
        reject.disabled = false;
      }
    };
  }

  window.SnappyHosted = {
    showApprovalDialog: showApprovalDialog,
    setBearerToken: function (t) { try { sessionStorage.setItem("snappy_hosted_bearer", String(t || "")); } catch (e) {} },
    startPairing: async function () {
      var r = await authedFetch("/api/hosted/pair/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      return r.json();
    },
  };
})();
