import { useCallback, useState } from "react"

import { api, type ApiError } from "@/api"
import { Fields, Technical } from "@/components/fields"
import { FIELD, Label, Notice, Segmented } from "@/components/kit"
import { Loaded, Nothing } from "@/components/load"
import { Panel } from "@/components/panel"
import { WorkflowIcon } from "@/components/workflow-icon"
import { exceptionLabel, humanize, stepTitle, when, workflowName } from "@/explain"
import { Button } from "@/tailadmin/ui/button"
import { cn } from "@/tailadmin/utils/cn"
import type { Exception, Item, Page } from "@/types"
import { Text, useLoad } from "@/ui"

const ACTIONS: Record<string, [string, string]> = {
  recheck: ["Check again", "Reads the applications again. Writes nothing."],
  resume: ["Resume", "Continues the work from what was proven."],
  reject: ["Reject", "Closes it without doing the remaining work."],
  escalate: ["Escalate", "Marks it for someone else to handle."],
  cancel: ["Cancel run", "Stops the run. What was already written stays."],
}
const STATUSES: Record<string, string> = { OPEN: "Open", ESCALATED: "Escalated", RESOLVED: "Resolved" }
const waiting = (category: string) => category === "required_approval"

const Cause = ({ category }: { category: string }) => (
  <span className={cn("inline-flex w-fit items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap", waiting(category) ? "border-brand-500/40 bg-brand-500/15 text-accent-ink" : "border-warn/30 bg-warn/10 text-warn")}>
    <svg aria-hidden width="6" height="6"><circle cx="3" cy="3" r="3" fill="currentColor" /></svg>
    {exceptionLabel(category)}
  </span>
)

const Items = ({ title, items, none }: { title: string; items: Item[]; none: string }) => (
  <section className="rounded-xl border border-line bg-raised p-3">
    <h3 className="text-sm font-semibold text-ink">{title}</h3>
    {items.length === 0 ? <p className="mt-1 text-sm text-soft">{none}</p> : (
      <ul className="mt-1 flex list-disc flex-col gap-1 pl-5 text-sm text-soft">
        {items.map((item, i) => <li key={i}>{stepTitle(item.step ?? "step")}{item.record ? <> (<Text>{item.record}</Text>)</> : null}</li>)}
      </ul>
    )}
  </section>
)

function Detail({ item, can, onActed }: { item: Exception; can: (p: string) => boolean; onActed: (message: string) => void }) {
  const [note, setNote] = useState("")
  const [problem, setProblem] = useState("")
  const act = async (action: string) => {
    setProblem("")
    try {
      await api(`/v1/exceptions/${encodeURIComponent(item.id)}/actions`, { method: "POST", body: { action, note } })
      onActed(`${item.business_key}: ${ACTIONS[action]?.[0] ?? action} recorded.`)
    } catch (e) {
      setProblem((e as ApiError).message)
    }
  }
  return (
    <section aria-label={`Exception ${item.business_key}`} className="flex min-w-0 flex-col gap-4">
      <Panel title={item.business_key} note={`${workflowName(item.workflow_id)}, ${when(item.updated_at)}`} action={<Cause category={item.category} />}>
        <div className="grid gap-3 md:grid-cols-3">
          <Items title="Written" items={item.completed} none="Nothing was written." />
          <Items title="Not done" items={item.pending} none="Nothing is left." />
          <Items title="Not proven" items={item.uncertain} none="Nothing is in doubt." />
        </div>
        <a href={`#/runs/${item.execution_id}`} className="text-sm font-medium text-accent-ink hover:underline">Open the run</a>
      </Panel>
      <Panel title="What you can do">
        {!["OPEN", "ESCALATED"].includes(item.status) ? <p className="text-sm text-soft">This exception is closed.</p> : !can("exception.resolve") ? <Notice>Your role can read exceptions but cannot act on them.</Notice> : (
          <>
            <div>
              <Label htmlFor="note">Note</Label>
              <input id="note" className={FIELD} value={note} onChange={(e) => setNote(e.target.value)} maxLength={300} />
            </div>
            <div className="flex flex-col gap-2">
              {item.options.map((option) => (
                <div key={option} className="flex items-center gap-3">
                  <Button variant="outline" size="sm" className="w-32" onClick={() => act(option)}>{ACTIONS[option]?.[0] ?? humanize(option)}</Button>
                  <span className="text-sm text-soft">{ACTIONS[option]?.[1]}</span>
                </div>
              ))}
            </div>
          </>
        )}
        {problem && <Notice tone="bad" role="alert">{problem}</Notice>}
        <Technical><Fields value={{ exception_id: item.id, run_id: item.execution_id, category: item.category, written: item.completed, not_done: item.pending, not_proven: item.uncertain }} /></Technical>
      </Panel>
    </section>
  )
}

export function Exceptions({ can, selected }: { can: (p: string) => boolean; selected?: string }) {
  const [status, setStatus] = useState("OPEN")
  const [cause, setCause] = useState("")
  const [done, setDone] = useState("")
  const [open, setOpen] = useState(selected)
  const load = useCallback(() => api<Page<Exception>>(`/v1/inbox/exceptions?limit=100&status=${status}`), [status])
  const state = useLoad(load)
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented label="Exceptions shown" value={status} onChange={(value) => { setStatus(value); setCause(""); setOpen(undefined); setDone("") }} options={Object.entries(STATUSES).map(([value, label]) => ({ value, label }))} />
        <Button variant="outline" size="sm" onClick={state.reload}>Refresh</Button>
      </div>
      {done && <Notice tone="good" role="status">{done}</Notice>}
      <Loaded state={state}>
        {(page) => {
          const causes = [...new Set(page.items.map((x) => x.category))].sort()
          const items = page.items.filter((x) => !cause || x.category === cause)
          const current = items.find((x) => x.id === open) ?? items[0]
          if (!current) return <Nothing>No exceptions here.</Nothing>
          return (
            <>
              {causes.length > 1 && <Segmented label="Cause" value={cause} onChange={(value) => { setCause(value); setOpen(undefined) }}
                options={[{ value: "", label: "All causes", count: page.items.length }, ...causes.map((c) => ({ value: c, label: exceptionLabel(c), count: page.items.filter((x) => x.category === c).length }))]} />}
              {page.total > page.items.length && <p className="text-sm text-soft">Showing the latest {page.items.length} of {page.total}.</p>}
              <div className="grid items-start gap-4 lg:grid-cols-[minmax(17rem,24rem)_minmax(0,1fr)]">
                <ul aria-label="Exceptions" className="custom-scrollbar flex max-h-80 flex-col gap-2 overflow-y-auto pr-1 lg:max-h-[calc(100vh-15rem)]">
                  {items.map((x) => (
                    <li key={x.id}>
                      <button type="button" aria-current={x.id === current.id} onClick={() => setOpen(x.id)}
                        className={cn("flex w-full items-center gap-3 rounded-xl border bg-panel p-3 text-left", x.id === current.id ? "border-brand-500 ring-3 ring-brand-500/20" : "border-line hover:border-brand-500/60")}>
                        <WorkflowIcon id={x.workflow_id} />
                        <span className="min-w-0 flex-1">
                          <span className="flex justify-between gap-2"><span className="truncate text-sm font-semibold text-ink"><Text>{x.business_key}</Text></span><span className="shrink-0 text-xs text-soft">{when(x.updated_at)}</span></span>
                          <span className={cn("block truncate text-xs", waiting(x.category) ? "text-accent-ink" : "text-warn")}>{exceptionLabel(x.category)}</span>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
                <Detail key={current.id} item={current} can={can} onActed={(message) => { setOpen(undefined); setDone(message); state.reload() }} />
              </div>
            </>
          )
        }}
      </Loaded>
    </>
  )
}
