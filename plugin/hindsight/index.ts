/**
 * Hindsight plugin for OpenCode v2.
 *
 * Server part. Sends events out, registers two in-chat tools (hindsight_ask,
 * hindsight_explore), and keeps one open
 * stream from the coordinator (GET /stream): run started, design ready, run ended,
 * and answers to hindsight_ask. A ready design goes to the main agent at once with
 * ctx.session.synthetic, mid-turn included (verified on OpenCode 2.2.5: a busy session
 * takes it between steps of the same turn, an idle one starts a turn, and it is never
 * typed "user"). The GUI part (gui-experimental.cjs, desktop app) shows the three
 * toasts.
 *
 * Rules honored here:
 *  - Event handling never blocks the session: sends get a 200ms budget and
 *    run detached; on failure they spool to
 *    ~/.hindsight/spool/<project>.jsonl and drain on the next load.
 *  - Events from child (sub-agent) sessions are ignored.
 *  - Duplicate idle events are deduplicated on (session, message ids) — the
 *    orchestrator deduplicates again.
 *  - The orchestrator being down changes nothing for the main session.
 *
 * The v2 plugin format
 * (export default {id, setup}), ctx.event.subscribe, ctx.session.context,
 * ctx.session.get, and ctx.tool.transform were verified against the
 * installed OpenCode 2.2.5 (see docs/VERIFY.md); every access stays defensive so
 * a mismatched surface degrades, never crashes.
 */

import * as fs from "node:fs"
import * as os from "node:os"
import * as path from "node:path"

const ORCHESTRATOR_URL =
  process.env.HINDSIGHT_URL ?? "http://127.0.0.1:8787"

const STREAM_RETRY_MS = 3000

const debugLog = path.join(os.homedir(), ".hindsight", "plugin.log")
function debug(...args: unknown[]): void {
  if (process.env.HINDSIGHT_DEBUG !== "1") return
  try {
    fs.mkdirSync(path.dirname(debugLog), { recursive: true })
    fs.appendFileSync(debugLog,
      `${new Date().toISOString()} ${args.map(String).join(" ")}\n`)
  } catch {}
}

/** Role across message shapes: v2 SessionMessageInfo uses .type, older
 * surfaces used .role. */
function roleOf(m: any): string {
  return m?.role ?? m?.type ?? ""
}

/** v2 wraps run-CLI prompts in literal quotes; strip one symmetric pair. */
function stripOuterQuotes(t: string): string {
  if (typeof t !== "string" || t.length < 2) return t
  const a = t[0], b = t[t.length - 1]
  if ((a === '"' && b === '"') || (a === "'" && b === "'")) return t.slice(1, -1)
  return t
}

/** Defensive text extraction across message shapes (plain .text, parts
 * arrays of strings or {type:"text", text} objects). Reasoning parts are
 * excluded: they are not user-visible transcript content. */
function messageText(info: any): string {
  if (!info) return ""
  if (typeof info.text === "string") return stripOuterQuotes(info.text)
  const parts = info.parts ?? info.content ?? []
  if (Array.isArray(parts)) {
    return parts
      .filter((p: any) =>
        typeof p === "string" ||
        (p?.type ? p.type === "text" : typeof p?.text === "string"))
      .map((p: any) => (typeof p === "string" ? p : p?.text ?? ""))
      .join("")
  }
  return ""
}

async function api(pathName: string, init?: RequestInit): Promise<any> {
  const res = await fetch(`${ORCHESTRATOR_URL}${pathName}`, {
    ...init,
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
  })
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`)
  return res.json()
}


export default {
  id: "hindsight-server",  // the GUI part (gui-experimental.cjs) is "hindsight"; OpenCode loads one plugin per id
  setup(ctx: any) {
    const project =
      ctx?.location?.directory ?? process.cwd()
    const spoolDir = path.join(os.homedir(), ".hindsight", "spool")
    const spoolFile = path.join(
      spoolDir,
      `project-${Buffer.from(project).toString("base64url").slice(0, 16)}.jsonl`)

    // seen user-message ids: first sighting of a user message = pre-turn
    const seenUserMessages = new Set<string>()
    // sessionID -> is a child (sub-agent) session
    const childSessions = new Map<string, boolean>()

    function send(event: Record<string, unknown>): void {
      void (async () => {
        const body = JSON.stringify({ ...event, project, ts: Date.now() / 1000 })
        try {
          const ac = new AbortController()
          const timer = setTimeout(() => ac.abort(), 200)
          const res = await fetch(`${ORCHESTRATOR_URL}/events`, {
            method: "POST",
            headers: { "content-type": "application/json" },
            body,
            signal: ac.signal,
          })
          clearTimeout(timer)
          if (!res.ok) throw new Error(`status ${res.status}`)
        } catch {
          try {
            fs.mkdirSync(spoolDir, { recursive: true })
            fs.appendFileSync(spoolFile, body + "\n")
          } catch {
            // spool itself failed; drop the event. The session must not suffer.
          }
        }
      })()
    }

    function drainSpool(): void {
      void (async () => {
        if (!fs.existsSync(spoolFile)) return
        const lines =
          fs.readFileSync(spoolFile, "utf8").split("\n").filter(Boolean)
        if (lines.length === 0) return
        const kept: string[] = []
        for (const line of lines) {
          try {
            const ac = new AbortController()
            const timer = setTimeout(() => ac.abort(), 500)
            const res = await fetch(`${ORCHESTRATOR_URL}/events`, {
              method: "POST",
              headers: { "content-type": "application/json" },
              body: line,
              signal: ac.signal,
            })
            clearTimeout(timer)
            if (!res.ok) kept.push(line)
          } catch {
            kept.push(line)
          }
        }
        try {
          if (kept.length === 0) fs.rmSync(spoolFile)
          else fs.writeFileSync(spoolFile, kept.join("\n") + "\n")
        } catch {}
      })()
    }

    async function isChildSession(sessionID: string): Promise<boolean> {
      if (!sessionID) return false
      if (childSessions.has(sessionID)) return childSessions.get(sessionID)!
      try {
        const s = await ctx.session.get({ sessionID })
        const child = Boolean(s?.parentID)
        childSessions.set(sessionID, child)
        return child
      } catch {
        return false
      }
    }

    // ------------------------------------------------------ event handling

    /** Event payload fields may be top-level or nested; both have been seen
     * across OpenCode builds. */
    function props(ev: any): any {
      return ev?.properties ?? ev?.data ?? ev ?? {}
    }
    function sessionIDOf(ev: any): string {
      const p = props(ev)
      return (
        ev?.sessionID ?? p?.sessionID ?? ev?.durable?.aggregateID ??
        p?.session ?? p?.info?.sessionID ?? "")
    }
    function messageOf(ev: any): any {
      const p = props(ev)
      return ev?.message ?? p?.info ?? p?.message ?? p ?? null
    }
    function filePathOf(ev: any): string {
      const p = props(ev)
      return (
        p?.file ?? p?.path ?? ev?.file?.path ?? p?.info?.file ?? "")
    }

    const knownSessions = new Set<string>()
    const busySessions = new Set<string>()
    // Sessions whose next turn was started by a delivery to an idle session. That
    // turn is the agent's reply to Hindsight, not something the user asked for.
    const deliveryTurns = new Set<string>()
    const handedOver = new Set<string>()

    /** Into the session as a synthetic message, now: never typed "user", so it is
     * never taken for a request, and a busy agent takes it between steps. */
    async function sendSynthetic(sid: string, text: string): Promise<void> {
      if (!busySessions.has(sid)) deliveryTurns.add(sid)
      await ctx.session.synthetic({ sessionID: sid, text })
    }

    async function onStreamEvent(ev: any): Promise<void> {
      const sid = ev?.session_id
      if (!sid) return
      if (ev.type === "design_ready") {
        const id = String(ev.delivery_id ?? "")
        if (!id || handedOver.has(id)) return
        handedOver.add(id)
        try {
          await sendSynthetic(sid, String(ev.text ?? ""))
          await fetch(`${ORCHESTRATOR_URL}/deliveries/${id}/sent`, { method: "POST" })
        } catch (e) {
          handedOver.delete(id) // resent from the backlog when the stream reconnects
          debug(`delivery failed: ${String(e)}`)
        }
      } else if (ev.type === "answer") {
        try {
          await sendSynthetic(sid, String(ev.text ?? ""))
        } catch (e) {
          debug(`answer not sent: ${String(e)}`)
        }
      }
    }

    /** One open stream from the coordinator; reconnects when it drops, and each
     * connection starts with every design not yet handed over. */
    async function followStream(signal: AbortSignal): Promise<void> {
      while (!signal.aborted) {
        try {
          const res = await fetch(`${ORCHESTRATOR_URL}/stream`, { signal })
          if (!res.ok || !res.body) throw new Error(`status ${res.status}`)
          const reader = res.body.getReader()
          const decoder = new TextDecoder()
          let buffer = ""
          for (;;) {
            const { value, done } = await reader.read()
            if (done) break
            buffer += decoder.decode(value, { stream: true })
            let cut: number
            while ((cut = buffer.indexOf("\n\n")) >= 0) {
              const block = buffer.slice(0, cut)
              buffer = buffer.slice(cut + 2)
              for (const line of block.split("\n")) {
                if (!line.startsWith("data: ")) continue
                try {
                  await onStreamEvent(JSON.parse(line.slice(6)))
                } catch {}
              }
            }
          }
        } catch (e) {
          if (signal.aborted) return
          debug(`stream dropped: ${String(e)}`)
        }
        await new Promise((r) => setTimeout(r, STREAM_RETRY_MS))
      }
    }

    /** A user prompt was admitted to a session's inbox (v2:
     * session.inbox.enqueued with item.type "user" and the prompt text).
     * Fires before execution starts, so the orchestrator's pre-turn
     * snapshot lands before the agent edits anything. */
    async function handleInboxEnqueued(ev: any): Promise<void> {
      const p = props(ev)
      const item = p?.item
      if (item?.type !== "user") return
      const sid = sessionIDOf(ev)
      if (!sid) return
      if (await isChildSession(sid)) return
      knownSessions.add(sid)
      busySessions.add(sid) // a turn is coming: nothing is released before it ends
      const text = messageText(item?.payload)
      deliveryTurns.delete(sid) // the user spoke: this turn is theirs
      const id = p?.inboxID ?? ""
      if (id && seenUserMessages.has(id)) return
      if (id) seenUserMessages.add(id)
      // The text goes with it, so the coordinator can store it and detect now
      // instead of when the turn ends.
      send({
        kind: "user_message",
        session_id: sid,
        turn_id: id || null,
        message_ids: id ? [id] : [],
        messages: text ? [{ id: id || undefined, role: "user", text, arrival: true }] : [],
      })
    }

    /** v1 surface (message.created/updated with role info): kept for
     * builds and API paths that still emit it. */
    async function handleMessageEvent(ev: any): Promise<void> {
      const m = messageOf(ev)
      const id = m?.id
      if (roleOf(m) !== "user" || !id) return
      const sid = sessionIDOf(ev)
      if (await isChildSession(sid)) return
      if (seenUserMessages.has(id)) return
      seenUserMessages.add(id)
      send({
        kind: "user_message",
        session_id: sid,
        turn_id: id,
        message_ids: [id],
      })
    }

    /** The session finished working (v2: session.execution.succeeded; v1:
     * session.idle). Fetch the transcript and emit turn_completed. */
    async function handleTurnEnd(ev: any): Promise<void> {
      const sid = sessionIDOf(ev)
      if (!sid) return
      if (await isChildSession(sid)) return
      knownSessions.add(sid)
      // The agent's review of a delivery is not a turn the user asked for.
      if (deliveryTurns.delete(sid)) return
      let msgs: readonly any[] = []
      try {
        // V2 message fetch — ctx.session.context({sessionID}).
        msgs = (await ctx.session.context({ sessionID: sid })) ?? []
      } catch {
        return
      }
      if (process.env.HINDSIGHT_DEBUG === "1") {
        try {
          debug("context fetch:",
            Array.isArray(msgs)
              ? `${msgs.length} messages: ` +
                (msgs ?? []).map((m: any) =>
                  `${roleOf(m)}(${(m?.content ?? m?.parts ?? [])
                    .map((p: any) => p?.type).join("+")})`).join(", ")
              : `non-array: ${JSON.stringify(msgs).slice(0, 800)}`)
        } catch {}
      }
      const ids = (msgs ?? []).map((m: any) => m.id)
      // Only the user's messages: nothing in the coordinator reads the agent's replies.
      // Usually these already arrived with session.inbox.enqueued; sent again in case
      // that event carried no text. The coordinator drops repeats.
      const messages = (msgs ?? [])
        .filter((m: any) => roleOf(m) === "user")
        .map((m: any) => ({
          id: m.id,
          role: "user",
          text: messageText(m),
        }))
      send({
        kind: "turn_completed",
        session_id: sid,
        message_ids: ids,
        messages,
      })
    }

    async function handleEvent(ev: any): Promise<void> {
      const type = ev?.type
      if (!type) return
      switch (type) {
        case "session.inbox.enqueued":
          await handleInboxEnqueued(ev)
          break
        case "message.updated":
          await handleMessageEvent(ev)
          break
        case "session.execution.started":
          busySessions.add(sessionIDOf(ev))
          break
        case "session.execution.succeeded":
        case "session.idle":
          busySessions.delete(sessionIDOf(ev))
          await handleTurnEnd(ev)
          break
        case "session.execution.failed":
        case "session.error":
          busySessions.delete(sessionIDOf(ev))
          send({ kind: "session_error", session_id: sessionIDOf(ev) })
          break
        case "message.removed":
          send({
            kind: "message_removed",
            session_id: sessionIDOf(ev),
            turn_id: messageOf(ev)?.id ?? null,
          })
          break
        // Event name against the running OpenCode version; the box
        // TTL (experiments.winner_box_ttl_hours) is the backstop if it never fires.
        case "session.deleted":
          send({ kind: "session_ended", session_id: sessionIDOf(ev) })
          break
        case "session.compaction.ended":
        case "session.compacted":
          send({ kind: "session_compacted", session_id: sessionIDOf(ev) })
          break
        case "file.edited":
          // batched at idle by the orchestrator; forwarded here
          send({
            kind: "files_edited",
            session_id: sessionIDOf(ev),
            paths: [filePathOf(ev)].filter(Boolean),
          })
          break
      }
    }

    // ------------------------------------------------------- in-chat tools

    void (async () => {
      try {
        await ctx.tool.transform((editor: any) => {
          editor.add({
            name: "hindsight_ask",
            description: [
              "Ask the engineer who built a Hindsight design a question about it.",
              "Hindsight's background engineers redesign this project's code knowing every",
              "request the user has made; a finished design arrives as a message naming its",
              "id and folder. That engineer still has its whole working session: the plan it",
              "followed, why the council chose it, the other designs it drew on, its code and",
              "test runs. Ask it before adopting part of a design, when its report is unclear,",
              "or to learn why it was built a certain way or what it tried and dropped. It",
              "can't see the project as it is now, so say what you changed if that matters.",
              "Usually answers within a few minutes, as this tool's result; a slower answer",
              "arrives later in this session as a message.",
            ].join(" "),
            input: {
              type: "object",
              properties: {
                design: { type: "string", description: "The design's id, from its message" },
                question: {
                  type: "string",
                  description: "One specific question, with any context the engineer needs",
                },
              },
              required: ["design", "question"],
              additionalProperties: false,
            },
            execute: async (input: any) => {
              const out = await api(`/designs/${input.design}/ask`, {
                method: "POST",
                body: JSON.stringify({ question: input.question }),
              })
              return { content: out?.pending ? String(out.note ?? "pending") : String(out?.answer ?? "") }
            },
          })
          editor.add({
            name: "hindsight_explore",
            description:
              "Ask Hindsight to run background explorations for this session now.",
            input: {
              type: "object",
              properties: {
                strategies: {
                  type: "string",
                  description:
                    "Comma-separated workers, such as open_redesign or direction_1 (optional)",
                },
              },
              additionalProperties: false,
            },
            execute: async (input: any, context: any) => ({
              content: JSON.stringify(await api("/explorations", {
                method: "POST",
                body: JSON.stringify({
                  session_id: context?.sessionID ?? "",
                  strategies: input.strategies
                    ?.split(",")
                    .map((s: string) => s.trim()),
                }),
              })),
            }),
          })
        })
      } catch (e) {
        debug(`tool registration failed: ${String(e)}`)
      }
    })()

    // ------------------------------------------------------------- startup

    drainSpool()
    debug(`server part loaded (project ${project})`)

    const controller = new AbortController()
    const debugTypes = new Set([
      "session.inbox.enqueued", "session.execution.succeeded",
      "session.execution.failed", "session.idle", "message.updated",
      "message.removed", "session.compaction.ended", "file.edited",
    ])
    void (async () => {
      try {
        for await (const ev of ctx.event.subscribe({
          signal: controller.signal,
        })) {
          try {
            if (process.env.HINDSIGHT_DEBUG === "1" &&
                ev?.type && debugTypes.has(ev.type)) {
              debug(`event ${ev.type}`,
                JSON.stringify(ev).slice(0, 600))
            }
            await handleEvent(ev)
          } catch {
            // never let hindsight break the user's session
          }
        }
      } catch {
        // stream aborted (shutdown)
      }
    })()

    void followStream(controller.signal)

    return () => {
      controller.abort()
    }
  },
}
