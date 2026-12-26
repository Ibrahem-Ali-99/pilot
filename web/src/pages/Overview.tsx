import { ActivityIcon, CheckIcon, CircleAlertIcon, ClockIcon, HourglassIcon, ShieldCheckIcon, UserCheckIcon, XIcon } from "lucide-react"
import { useCallback, useEffect, useState, type ReactNode } from "react"

import { decider } from "@/lib/people"
import { api } from "@/api"
import { FlowMap } from "@/components/flow-map"
import { Loaded, Nothing } from "@/components/load"
import { OutcomeRings } from "@/components/outcome-rings"
import { Panel } from "@/components/panel"
import { RunTable } from "@/components/run-table"
import { RunsOverTime } from "@/components/runs-chart"
import { Sparkline } from "@/components/sparkline"
import { brief, exceptionLabel, workflowName } from "@/explain"
import { OUTCOMES, outcomeOf, overTime } from "@/lib/outcome"
import { ago, median, moment, remaining, span } from "@/lib/time"
import { buttonVariants } from "@/tailadmin/ui/button"
import { Card } from "@/tailadmin/ui/card"
import { cn } from "@/tailadmin/utils/cn"
import type { Approval, Connection, Exception, Page, Run } from "@/types"
import { Text, useLoad } from "@/ui"

/** Every run, a hundred at a time; the newest two thousand are enough for the pictures. */
async function allRuns(): Promise<Run[]> {
  const runs: Run[] = []
  for (let offset = 0; offset < 2000; offset += 100) {
    const page = await api<Page<Run>>(`/v1/history?limit=100&offset=${offset}`)
    runs.push(...page.items)
    if (runs.length >= page.total || page.items.length === 0) break
  }
  return runs
}

interface Data {
  runs: Run[]; pending?: Page<Approval>; decided: Approval[]; exceptions?: Page<Exception>; connections?: Connection[]; read: number
}

function Metric({ label, value, note, icon, tone = "text-accent-ink", trend, trendLabel, chart, href }: {
  label: string; value: ReactNode; note: string; icon: ReactNode; tone?: string; trend?: number[]; trendLabel?: string; chart?: ReactNode; href: string
}) {
  return (
    <a href={href} className="group min-w-0">
      <Card className="h-full gap-0 overflow-hidden p-0 group-hover:border-brand-500 sm:p-0">
        <div className="flex items-center justify-between gap-2 px-5 pt-4">
          <span className="text-sm leading-snug text-soft">{label}</span>
          <span aria-hidden className={cn("[&_svg]:size-4", tone)}>{icon}</span>
        </div>
        <p className="px-5 pt-1 text-heading-five font-bold text-ink tabular-nums">{value}</p>
        <p className="px-5 text-xs text-soft">{note}</p>
        <div className={cn("mt-3 flex h-10 items-end", tone)}>{chart ? <div className="w-full px-5 pb-4">{chart}</div> : trend && <Sparkline values={trend} label={trendLabel ?? label} className="size-full" />}</div>
      </Card>
    </a>
  )
}

/** A bar cut into parts, two units of gap between them. */
function Split({ parts, label }: { parts: { share: number; color: string }[]; label: string }) {
  return (
    <svg className="h-2 w-full" viewBox="0 0 100 8" preserveAspectRatio="none" role="img" aria-label={label}>
      {parts.map((p, i) => (
        <rect key={i} x={parts.slice(0, i).reduce((sum, q) => sum + q.share, 0) * 100} width={Math.max(p.share * 100 - 1.5, 0.5)} height="8" fill={p.color} />
      ))}
    </svg>
  )
}

const causeColor = (category: string) => (category === "required_approval" ? "#6172f3" : "#f79009")

interface Happening { key: string; at: string; icon: ReactNode; tone: string; title: ReactNode; detail: string; href: string }

/** What happened, newest first, read from the runs and the approval requests. */
function activity({ runs, pending, decided }: Data): Happening[] {
  const finished: Happening[] = runs.filter((r) => r.finished_at).map((r) => {
    const outcome = outcomeOf(r)
    return {
      key: r.id, at: r.finished_at!, href: `#/runs/${r.id}`,
      icon: outcome === "verified" ? <CheckIcon /> : <XIcon />,
      tone: outcome === "verified" ? "text-ok" : outcome === "failed" ? "text-bad" : "text-warn",
      title: <><Text>{r.business_key}</Text> {outcome === "verified" ? "verified" : outcome === "failed" ? "failed" : "stopped"}</>,
      detail: brief(r.state, r.result, r.error_category),
    }
  })
  const asked: Happening[] = (pending?.items ?? []).map((a) => ({
    key: a.id, at: a.created_at, href: `#/runs/${a.execution_id}`, icon: <HourglassIcon />, tone: "text-accent-ink",
    title: <><Text>{a.business_key}</Text> needs approval</>, detail: workflowName(a.workflow_id),
  }))
  const answered: Happening[] = decided.filter((a) => a.decided_at).map((a) => ({
    key: a.id, at: a.decided_at!, href: `#/runs/${a.execution_id}`, icon: <UserCheckIcon />, tone: a.status === "REJECTED" ? "text-warn" : "text-ok",
    title: <><Text>{a.business_key}</Text> {a.status === "REJECTED" ? "rejected" : "approved"}</>, detail: `By ${decider(a.decided_by_name)}`,
  }))
  return [...finished, ...asked, ...answered].sort((a, b) => moment(b.at) - moment(a.at)).slice(0, 12)
}

/** How the runs ended or stand, for the bar under the verified rate. */
function outcomeSplit(runs: Run[]) {
  const words = { verified: "verified", stopped: "stopped safely", failed: "failed", waiting: "waiting" } as const
  return OUTCOMES.flatMap((o) => {
    const count = runs.filter((r) => outcomeOf(r) === o.key).length
    return o.key === "other" || count === 0 ? [] : [{ count, word: words[o.key], color: o.color }]
  })
}

function Causes({ items }: { items: Exception[] }) {
  const causes = [...new Set(items.map((e) => e.category))]
    .map((category) => ({ category, items: items.filter((e) => e.category === category) }))
    .sort((a, b) => b.items.length - a.items.length)
  const most = causes[0]?.items.length ?? 1
  if (causes.length === 0) return <Nothing>Nothing needs a person.</Nothing>
  return (
    <ul className="flex flex-col gap-3">
      {causes.map((c) => (
        <li key={c.category}>
          <a href={`#/exceptions/${c.items[0]!.id}`} className="group block">
            <span className="flex justify-between gap-3 text-sm">
              <span className="font-medium text-ink group-hover:text-accent-ink">{exceptionLabel(c.category)}</span>
              <span className="text-ink tabular-nums">{c.items.length}</span>
            </span>
            <svg aria-hidden className="mt-1.5 h-1.5 w-full" preserveAspectRatio="none" viewBox="0 0 100 6">
              <rect width="100" height="6" fill="var(--raised)" />
              <rect width={(c.items.length / most) * 100} height="6" fill={causeColor(c.category)} />
            </svg>
          </a>
        </li>
      ))}
    </ul>
  )
}

export function Overview({ can }: { can: (p: string) => boolean }) {
  const approvalsAllowed = can("approval.read")
  const exceptionsAllowed = can("exception.read")
  const connectionsAllowed = can("connection.read")
  const load = useCallback(async (): Promise<Data> => {
    const inbox = (status: string, limit: number) => api<Page<Approval>>(`/v1/inbox/approvals?status=${status}&limit=${limit}`)
    const [runs, pending, consumed, rejected, exceptions, connections] = await Promise.all([
      allRuns(),
      approvalsAllowed ? inbox("PENDING", 100) : undefined,
      approvalsAllowed ? inbox("CONSUMED", 20) : undefined,
      approvalsAllowed ? inbox("REJECTED", 20) : undefined,
      exceptionsAllowed ? api<Page<Exception>>("/v1/inbox/exceptions?status=OPEN&limit=100") : undefined,
      connectionsAllowed ? api<Connection[]>("/v1/connections") : undefined,
    ])
    return { runs, pending, decided: [...(consumed?.items ?? []), ...(rejected?.items ?? [])], exceptions, connections, read: Date.now() }
  }, [approvalsAllowed, exceptionsAllowed, connectionsAllowed])
  const state = useLoad(load)
  const { reload } = state
  const [now, setNow] = useState(() => Date.now())
  // The page keeps itself current while it is being looked at.
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.hidden) return
      setNow(Date.now())
      reload()
    }, 5000)
    return () => window.clearInterval(timer)
  }, [reload])
  return (
    <Loaded state={state}>
      {(data) => {
        const { runs, pending, exceptions, connections } = data
        const at = Math.max(now, data.read)
        const finished = runs.filter((r) => r.finished_at)
        const verified = runs.filter((r) => r.state === "SUCCEEDED").length
        const buckets = overTime(runs).filter((b) => b.runs.length > 0)
        const counts = Object.fromEntries([...new Set(runs.map((r) => r.workflow_id))].map((id) => {
          const mine = runs.filter((r) => r.workflow_id === id)
          return [id, { runs: mine.length, verified: mine.filter((r) => r.state === "SUCCEEDED").length }]
        }))
        const typical = median(finished.map((r) => r.duration_s!).filter((d) => d !== null))
        const queue = [...(pending?.items ?? [])].sort((a, b) => moment(a.expires_at) - moment(b.expires_at))
        const next = queue[0]
        const left = next ? Math.min(1, Math.max(0, (moment(next.expires_at) - at) / (moment(next.expires_at) - moment(next.created_at)))) : 0
        const split = outcomeSplit(runs)
        const causes = [...(exceptions?.items ?? [])].sort((a, b) => a.category.localeCompare(b.category))
        if (runs.length === 0) return <Nothing>No runs yet. Start one on the New run page.</Nothing>
        return (
          <>
            <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-5">
              <Metric label="Verified rate" value={finished.length ? `${Math.round((verified / finished.length) * 100)}%` : "—"} note={split.map((p) => `${p.count} ${p.word}`).join(", ") || "No finished runs"} icon={<ShieldCheckIcon />} tone="text-ok" href="#/runs"
                chart={<Split label="Verified, stopped safely and waiting runs" parts={split.map((p) => ({ share: p.count / split.reduce((sum, q) => sum + q.count, 0), color: p.color }))} />} />
              <Metric label="Runs" value={runs.length} note={`${runs.filter((r) => r.state === "FAILED").length} ended without completing`} icon={<ActivityIcon />} href="#/runs"
                trend={overTime(runs).map((b) => b.runs.length)} trendLabel="Runs started over time" />
              {pending && <Metric label="Waiting for approval" value={pending.total} note={next ? `Next expires: ${remaining(next.expires_at, at)}` : "Nothing is waiting"} icon={<HourglassIcon />} href="#/approvals"
                chart={next && <Split label="Time left on the next request" parts={[{ share: left, color: "#6172f3" }, { share: 1 - left, color: "var(--line)" }]} />} />}
              {exceptions && <Metric label="Open exceptions" value={exceptions.total} note="Records that need a person" icon={<CircleAlertIcon />} tone="text-warn" href="#/exceptions"
                chart={causes.length > 0 && <Split label="Open exceptions by cause" parts={[...new Set(causes.map((e) => e.category))].map((c) => ({ share: causes.filter((e) => e.category === c).length / causes.length, color: causeColor(c) }))} />} />}
              <Metric label="Typical duration" value={span(typical)} note="Median of finished runs" icon={<ClockIcon />} href="#/runs"
                trend={buckets.map((b) => median(b.runs.flatMap((r) => (r.duration_s === null ? [] : [r.duration_s]))) ?? 0)} trendLabel="Median duration over time" />
            </div>

            <div className="grid gap-4 xl:grid-cols-12">
              <Panel className="xl:col-span-8" title="Live flow" note="Records read from the source system, entered into the target and read back.">
                <div className="flex w-full flex-1 flex-col justify-center"><FlowMap counts={counts} connections={connections} /></div>
              </Panel>
              <Panel className="xl:col-span-4" title="Outcomes by workflow" note="Verified runs out of all runs.">
                <OutcomeRings runs={runs} />
              </Panel>

              {pending && (
                <Panel className="xl:col-span-4" title="Approval queue" note="PILOT waits before the protected step." action={<a className="shrink-0 text-sm font-medium whitespace-nowrap text-accent-ink hover:underline" href="#/approvals">All approvals</a>}>
                  {queue.length === 0 ? <Nothing>Nothing is waiting.</Nothing> : (
                    <ul className="flex flex-col divide-y divide-line">
                      {queue.slice(0, 5).map((a) => (
                        <li key={a.id} className="flex items-center gap-3 py-3 first:pt-0">
                          <span className="min-w-0 flex-1">
                            <a href={`#/runs/${a.execution_id}`} className="block truncate text-sm font-semibold text-ink hover:text-accent-ink"><Text>{a.business_key}</Text></a>
                            <span className="flex items-center gap-1 text-xs text-soft"><ClockIcon className="size-3" />{remaining(a.expires_at, at)}</span>
                          </span>
                          <a className={buttonVariants({ size: "sm" })} href={`#/approvals/${a.id}`} aria-label={`Review ${a.business_key}`}>Review</a>
                        </li>
                      ))}
                    </ul>
                  )}
                </Panel>
              )}
              {exceptions && (
                <Panel className="xl:col-span-4" title="Exceptions by cause" note={`${exceptions.total} open`}>
                  <Causes items={exceptions.items} />
                </Panel>
              )}
              <Panel className="xl:col-span-4" title="Runs over time" note="When runs started, and how they ended.">
                <RunsOverTime runs={runs} />
              </Panel>

              <Panel className="xl:col-span-8" title="Recent runs" action={<a className="text-sm font-medium text-accent-ink hover:underline" href="#/runs">All runs</a>}>
                <RunTable runs={runs.slice(0, 9)} />
              </Panel>
              <Panel className="xl:col-span-4" title="Activity" note="Updates by itself every five seconds.">
                <ol aria-live="off" className="flex flex-col gap-3">
                  {activity(data).map((h) => (
                    <li key={h.key + h.at}>
                      <a href={h.href} className="group flex items-start gap-3">
                        <span aria-hidden className={cn("mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-raised [&_svg]:size-3.5", h.tone)}>{h.icon}</span>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-sm font-medium text-ink group-hover:text-accent-ink">{h.title}</span>
                          <span className="block truncate text-xs text-soft">{h.detail}</span>
                        </span>
                        <span className="shrink-0 text-xs text-soft">{ago(h.at, at)}</span>
                      </a>
                    </li>
                  ))}
                </ol>
              </Panel>
            </div>
          </>
        )
      }}
    </Loaded>
  )
}
