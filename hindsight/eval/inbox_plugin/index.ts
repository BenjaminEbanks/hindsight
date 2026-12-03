// Evaluation only: the main agent's stand-in for the Hindsight plugin's delivery.
//
// In the evaluation the main agent runs in its own box, one `opencode run` per message,
// so the coordinator cannot reach its session. The runner writes a design's pointer
// message to /work/inbox/<id>.md while a turn is running, and this sends it into the
// session with ctx.session.synthetic, as the real plugin does: mid-turn, never typed
// "user".
import * as fs from "node:fs"
import * as path from "node:path"

const DIR = process.env.HS_INBOX_DIR ?? "/work/inbox"
const LOG = process.env.HS_INBOX_LOG ?? "/work/inbox-plugin.log"

function log(...parts: unknown[]): void {
  try {
    fs.appendFileSync(LOG, `${new Date().toISOString()} ${parts.map(String).join(" ")}\n`)
  } catch {}
}

export default {
  id: "hindsight-eval-inbox",
  setup(ctx: any) {
    let sessionID = ""
    const ac = new AbortController()
    log("loaded")
    ;(async () => {
      for await (const ev of ctx.event.subscribe({ signal: ac.signal })) {
        const e: any = ev
        if (e?.type !== "session.execution.started" && e?.type !== "session.inbox.enqueued") continue
        const p = e?.properties ?? e?.data ?? e ?? {}
        const sid = e?.sessionID ?? p?.sessionID ?? e?.durable?.aggregateID ?? p?.info?.sessionID ?? ""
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
        names = fs.readdirSync(DIR).filter((n) => n.endsWith(".md")).sort()
      } catch {
        return
      }
      for (const name of names) {
        const file = path.join(DIR, name)
        try {
          const text = fs.readFileSync(file, "utf8")
          await ctx.session.synthetic({ sessionID, text })
          fs.renameSync(file, file.replace(/\.md$/, ".sent"))
          log("sent", name)
        } catch (e: any) {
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
