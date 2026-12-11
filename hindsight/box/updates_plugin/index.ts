// Placed in a worker's box by the coordinator, in /work, and installed by the driver in the
// box's global OpenCode plugins folder, so it is never part of the worker's project.
//
// The coordinator writes each user message that arrives during the work to
// /work/updates/u-<id>.json. This sends each one into the worker's own session as soon as it
// appears, so the worker takes it in mid-turn instead of only when it thinks to look.
import * as fs from "node:fs"
import * as path from "node:path"

const DIR = process.env.HS_UPDATES_DIR ?? "/work/updates"
const LOG = process.env.HS_UPDATES_LOG ?? "/work/updates-plugin.log"

function log(...parts: unknown[]): void {
  try {
    fs.appendFileSync(LOG, `${new Date().toISOString()} ${parts
      .map((p) => (typeof p === "string" ? p : JSON.stringify(p))).join(" ")}\n`)
  } catch {}
}

export function render(name: string, raw: string): string {
  let text = raw
  try {
    text = String(JSON.parse(raw).text ?? raw)
  } catch {}
  const label = name.replace(/\.json$/, "")
  return `NEW USER MESSAGE ${label}, sent while you work. It carries the same weight as ` +
    `the earlier ones, and where it disagrees with them it wins:\n\n${text}\n\n` +
    `List ${label} under "messages_accounted_for" in your final JSON once your work ` +
    `reflects it.`
}

export default {
  id: "hindsight-updates",
  setup(ctx: any) {
    let sessionID = ""
    const sent = new Set<string>()
    const ac = new AbortController()
    log("loaded")
    ;(async () => {
      for await (const ev of ctx.event.subscribe({
        signal: ac.signal, types: ["session.execution.started", "session.inbox.enqueued"],
      })) {
        const sid = (ev as any).data?.sessionID
        if (sid && !sessionID) {
          sessionID = sid
          log("session", sid)
        }
      }
    })().catch((e) => log("subscribe error", String(e)))
    const timer = setInterval(async () => {
      if (!sessionID) return
      let names: string[] = []
      try {
        names = fs.readdirSync(DIR).filter((n) => n.endsWith(".json")).sort()
      } catch {
        return
      }
      for (const name of names) {
        if (sent.has(name)) continue
        sent.add(name)
        try {
          const text = render(name, fs.readFileSync(path.join(DIR, name), "utf8"))
          await ctx.session.prompt({ sessionID, text })
          log("sent", name)
        } catch (e: any) {
          sent.delete(name) // tried again next second
          log("send error", name, String(e?.message ?? e))
        }
      }
    }, 1000)
    return () => {
      clearInterval(timer)
      ac.abort()
    }
  },
}
