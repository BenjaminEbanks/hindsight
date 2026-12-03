/**
 * Hindsight plugin for OpenCode v2 — GUI part. Recipient: the user.
 *
 * Runs in the OpenCode Desktop window and shows three toasts, from the coordinator's
 * one stream (GET /stream):
 *  - a run started: "background agents are working on a redesign"
 *  - a design was delivered, with a View button that opens its REPORT.md
 *  - a run ended with nothing
 * There are no adopt or dismiss buttons: the main agent applies what it wants with its
 * own edit tools, once the user agrees, and a design it does not use is simply left.
 *
 * Install location (verified): this file must live in the GLOBAL plugins dir
 * (~/.config/opencode/plugins/hindsight/); the desktop's window-side plugin host lists
 * only the sidecar server's plugins. The coordinator has CORS enabled because window
 * fetches are cross-origin. `hindsight init` installs it.
 *
 * Environment rules (verified against the desktop app's GUI-bundle loader,
 * 2026-11-01): a CommonJS shim, no `process`, no Node builtins, so browser globals only.
 * Ctx.toast.show({title, description?, variant, duration?, persistent?,
 * actions?: [{label, run}]}) and ctx.attention.notify({title, message?, id?, session?})
 * were verified; how to open a file from the window was not, so View tries the
 * surfaces that may exist and otherwise shows the path. Every access is defensive.
 */
"use strict"

// No environment override in this part (the desktop window has no
// `process`): the orchestrator is always localhost:8787. Debug lines go
// to POST /debug/gui -> ~/.hindsight/gui-plugin.log (fire-and-forget).
var ORCHESTRATOR_URL = "http://127.0.0.1:8787"
var STREAM_RETRY_MS = 5000

function log() {
  var parts = []
  for (var i = 0; i < arguments.length; i++) parts.push(String(arguments[i]))
  setTimeout(function () {
    try {
      var ac = new AbortController()
      setTimeout(function () { ac.abort() }, 800)
      fetch(ORCHESTRATOR_URL + "/debug/gui", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ lines: [parts.join(" ")] }),
        signal: ac.signal,
      }).catch(function () {})
    } catch (e) {}
  }, 0)
}

function withTimeout(ms) {
  var ac = new AbortController()
  var t = setTimeout(function () { ac.abort() }, ms)
  return { signal: ac.signal, done: function () { clearTimeout(t) } }
}

/** Resolve a nudge's session to {server, id} so the notification can
 * open it; undefined when it is not mounted in this window. */
function sessionRef(ctx, sessionID) {
  if (!sessionID) return undefined
  try {
    var refs = ctx.sessions && ctx.sessions.list ? ctx.sessions.list() : []
    for (var i = 0; i < refs.length; i++) {
      if (refs[i] && refs[i].id === sessionID) {
        return { server: refs[i].server && refs[i].server.id, id: sessionID }
      }
    }
  } catch (e) {}
  return undefined
}

function toast(ctx, opts) {
  try {
    var show = ctx && ctx.toast && ctx.toast.show
    if (typeof show === "function") { show(opts); return true }
  } catch (e) { log("gui toast.show failed: " + String(e)) }
  return false
}

function postJSON(path, body, timeoutMs) {
  var t = withTimeout(timeoutMs || 2000)
  return fetch(ORCHESTRATOR_URL + path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body || {}),
    signal: t.signal,
  }).then(function (res) {
    t.done()
    return res.json().then(function (j) {
      return { status: res.status, body: j }
    }, function () { return { status: res.status, body: {} } })
  })
}

/** View: open the design's REPORT.md if this window offers a way, else show its path. */
function viewReport(ctx, ev) {
  var report = String((ev && ev.report) || "")
  var opened = false
  var tries = [
    ctx && ctx.files && ctx.files.open,
    ctx && ctx.editor && ctx.editor.open,
    ctx && ctx.shell && ctx.shell.openPath,
  ]
  for (var i = 0; i < tries.length && !opened; i++) {
    if (typeof tries[i] !== "function") continue
    try { tries[i](report); opened = true } catch (e) { log("gui open failed: " + String(e)) }
  }
  if (!opened) {
    toast(ctx, {
      title: "Hindsight report",
      description: report ? "Open " + report : "This design has no report.",
      variant: "default",
      duration: 30000,
    })
  }
}

var shown = {}

function onEvent(ctx, ev) {
  var key = ev && (ev.type + ":" + (ev.delivery_id || ev.run_id || ev.id))
  if (!ev || shown[key]) return
  shown[key] = true
  if (ev.type === "run_started") {
    toast(ctx, {
      title: "Hindsight",
      description: "Background agents are working on a redesign.",
      variant: "loading",
      duration: 8000,
    })
  } else if (ev.type === "design_ready") {
    var displayed = toast(ctx, {
      title: "Hindsight: a redesign was delivered",
      description: String(ev.summary || "").slice(0, 300),
      variant: "success",
      persistent: true,
      actions: [{ label: "View", run: function () { viewReport(ctx, ev) } }],
    })
    try {
      var notify = ctx && ctx.attention && ctx.attention.notify
      if (typeof notify === "function") {
        notify({
          title: "Hindsight: a redesign was delivered",
          message: String(ev.summary || "").slice(0, 300),
          id: "hindsight-design-" + (ev.delivery_id || ""),
          session: sessionRef(ctx, ev.session_id),
        })
      }
    } catch (e) { log("gui attention.notify failed: " + String(e)) }
    // The record of what the user saw.
    postJSON("/nudges/" + encodeURIComponent(String(ev.delivery_id || "")) + "/ack",
      { displayed: displayed }, 1000).catch(function () {})
  } else if (ev.type === "run_ended") {
    toast(ctx, {
      title: "Hindsight",
      description: "The background run ended without a redesign.",
      variant: "default",
      duration: 8000,
    })
  }
}

function follow(ctx, signal) {
  void (async function () {
    while (!signal.aborted) {
      try {
        var res = await fetch(ORCHESTRATOR_URL + "/stream", { signal: signal })
        if (!res.ok || !res.body) throw new Error("status " + res.status)
        var reader = res.body.getReader()
        var decoder = new TextDecoder()
        var buffer = ""
        for (;;) {
          var chunk = await reader.read()
          if (chunk.done) break
          buffer += decoder.decode(chunk.value, { stream: true })
          var cut
          while ((cut = buffer.indexOf("\n\n")) >= 0) {
            var block = buffer.slice(0, cut)
            buffer = buffer.slice(cut + 2)
            var lines = block.split("\n")
            for (var i = 0; i < lines.length; i++) {
              if (lines[i].indexOf("data: ") !== 0) continue
              try { onEvent(ctx, JSON.parse(lines[i].slice(6))) } catch (e) {}
            }
          }
        }
      } catch (e) {
        if (signal.aborted) return
        log("gui stream dropped: " + String(e))
      }
      await new Promise(function (r) { setTimeout(r, STREAM_RETRY_MS) })
    }
  })()
}

function setup(ctx) {
  log("gui part loaded in window")
  var ac = new AbortController()
  follow(ctx, ac.signal)
  return function () { ac.abort() }
}

var definition = { id: "hindsight", setup: setup }
module.exports = definition
module.exports.default = definition
