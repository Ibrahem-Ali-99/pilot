import { useCallback } from "react"

import { api } from "@/api"
import { Fields, Technical } from "@/components/fields"
import { Loaded, Nothing } from "@/components/load"
import { Panel } from "@/components/panel"
import { WorkflowIcon } from "@/components/workflow-icon"
import { humanize, stepTitle, workflowName } from "@/explain"
import { ChevronDownIcon } from "@/tailadmin/icons"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/tailadmin/ui/collapsible"
import { cn } from "@/tailadmin/utils/cn"
import type { Connection, Graph, Statistics, Workflow } from "@/types"
import { useLoad } from "@/ui"

// The same names the overview gives the applications.
const SYSTEMS: Record<string, string> = { portal: "Customer portal", warehouse: "Warehouse portal" }
const TAG = "rounded-full border px-2 text-xs font-medium whitespace-nowrap"

function Steps({ id, version }: { id: string; version: number }) {
  const load = useCallback(() => api<Graph>(`/v1/catalog/workflows/${encodeURIComponent(id)}/versions/${version}/graph`), [id, version])
  const state = useLoad(load)
  return (
    <Loaded state={state}>
      {(graph) => (
        <>
          <ol className="flex flex-col">
            {graph.nodes.map((n, i) => (
              <li key={n.id} className="relative flex gap-3 pb-3 last:pb-0">
                {i < graph.nodes.length - 1 && <span aria-hidden className="absolute top-6 bottom-0 left-3 w-px bg-line" />}
                <span aria-hidden className={cn("flex size-6 shrink-0 items-center justify-center rounded-full border text-xs tabular-nums", n.mutating ? "border-brand-500 bg-brand-500 text-white" : "border-line bg-raised text-soft")}>{i + 1}</span>
                <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 pt-0.5 text-sm text-ink">
                  {stepTitle(n.id)}
                  {n.mutating && <span className={cn(TAG, "border-brand-500/40 bg-brand-500/15 text-accent-ink")}>Writes</span>}
                  {n.approval_policy && <span className={cn(TAG, "border-warn/30 bg-warn/10 text-warn")}>Needs approval</span>}
                </span>
              </li>
            ))}
          </ol>
          <Technical><Fields value={graph.nodes.map((n) => ({ step: n.id, action: n.action, ...(n.connection && { connection: n.connection }), ...(n.description && { description: n.description }) }))} /></Technical>
        </>
      )}
    </Loaded>
  )
}

function Workflows({ counts }: { counts: boolean }) {
  const load = useCallback(async () => {
    const [list, stats] = await Promise.all([api<Workflow[]>("/v1/catalog/workflows"), counts ? api<Statistics>("/v1/statistics") : Promise.resolve({ workflows: [] })])
    return { list, stats }
  }, [counts])
  const state = useLoad(load)
  return (
    <Loaded state={state}>
      {({ list, stats }) => list.length === 0 ? <Nothing>No workflow is published.</Nothing> : (
        <div className="grid items-start gap-4 lg:grid-cols-3">
          {list.map((w) => {
            const mine = stats.workflows.find((s) => s.workflow_id === w.workflow_id)
            const parts = [
              { label: "Verified", value: mine?.states["SUCCEEDED"] ?? 0, color: "#12b76a" },
              { label: "Stopped", value: mine?.states["FAILED"] ?? 0, color: "#f79009" },
              { label: "Waiting", value: mine?.states["AWAITING_APPROVAL"] ?? 0, color: "#6172f3" },
            ]
            return (
              <Panel key={w.workflow_id} title={workflowName(w.workflow_id)} note={`Version ${w.published_version} is published`} action={<WorkflowIcon id={w.workflow_id} />}>
                {mine && mine.total > 0 && (
                  <>
                    <p className="text-heading-five font-bold text-ink tabular-nums">{mine.total} <span className="text-sm font-normal text-soft">runs</span></p>
                    <svg className="h-2 w-full" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden>
                      {parts.map((p, i) => <rect key={p.label} x={(parts.slice(0, i).reduce((s, q) => s + q.value, 0) / mine.total) * 100} width={Math.max((p.value / mine.total) * 100 - 1, 0)} height="8" fill={p.color} />)}
                    </svg>
                    <p className="flex flex-wrap gap-x-4 text-xs text-soft">
                      {parts.map((p) => <span key={p.label} className="flex items-center gap-1.5"><svg aria-hidden width="8" height="8"><circle cx="4" cy="4" r="4" fill={p.color} /></svg>{p.label} {p.value}</span>)}
                    </p>
                  </>
                )}
                <Collapsible>
                  <CollapsibleTrigger className="group flex w-full items-center justify-between rounded-lg border border-line px-3 py-2 text-sm font-medium text-ink hover:bg-raised">
                    Steps
                    <ChevronDownIcon className="size-4 group-data-panel-open:rotate-180" />
                  </CollapsibleTrigger>
                  <CollapsibleContent><div className="pt-4"><Steps id={w.workflow_id} version={w.published_version} /></div></CollapsibleContent>
                </Collapsible>
              </Panel>
            )
          })}
        </div>
      )}
    </Loaded>
  )
}

function Connections() {
  const load = useCallback(() => api<Connection[]>("/v1/connections"), [])
  const state = useLoad(load)
  return (
    <Panel title="Connections" note="The applications PILOT may reach.">
      <Loaded state={state}>
        {(list) => list.length === 0 ? <Nothing>No connection is set up.</Nothing> : (
          <>
            <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {list.map((c) => (
                <li key={c.name} className="flex items-center justify-between gap-3 rounded-xl border border-line bg-raised p-3">
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-semibold text-ink">{SYSTEMS[c.name] ?? humanize(c.name)}</span>
                    <span className="block text-xs text-soft">{c.kind === "browser" ? "Its screens, through a browser" : "Its API"}</span>
                  </span>
                  <span className={cn("flex items-center gap-1.5 text-xs font-medium", c.status === "active" ? "text-ok" : "text-warn")}>
                    <svg aria-hidden width="8" height="8"><circle cx="4" cy="4" r="4" fill="currentColor" /></svg>
                    {humanize(c.status)}
                  </span>
                </li>
              ))}
            </ul>
            <Technical><Fields value={list.map((c) => ({ name: c.name, address: c.base_origin, allowed: c.allowed_methods.join(", "), version: c.version }))} /></Technical>
          </>
        )}
      </Loaded>
    </Panel>
  )
}

export function Catalog({ can }: { can: (p: string) => boolean }) {
  return (
    <>
      {can("workflow.read") && <Workflows counts={can("execution.read")} />}
      {can("connection.read") && <Connections />}
    </>
  )
}
