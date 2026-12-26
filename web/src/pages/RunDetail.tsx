import { ArrowLeftIcon, ChevronDownIcon } from "lucide-react"
import { useCallback, useEffect, useState } from "react"

import { decider } from "@/lib/people"
import { api, type ApiError } from "@/api"
import { Fields, Technical } from "@/components/fields"
import { Loaded, Nothing } from "@/components/load"
import { Panel } from "@/components/panel"
import { DocumentsPanel, RecordPanel } from "@/components/run-record"
import { StageProgress } from "@/components/stage-progress"
import { StateBadge } from "@/components/state-badge"
import { Timeline, type Entry, type Mark } from "@/components/timeline"
import { WorkflowIcon } from "@/components/workflow-icon"
import { brief, clock, explain, humanize, isFailure, resultOf, STEPS, stepTitle, when, workflowName, WRITES } from "@/explain"
import { compare, documents } from "@/lib/record"
import { progress, stageOf, STAGES, type Stage } from "@/lib/stages"
import { moment, remaining, span } from "@/lib/time"
import { Button, buttonVariants } from "@/tailadmin/ui/button"
import { Card } from "@/tailadmin/ui/card"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/tailadmin/ui/collapsible"
import { cn } from "@/tailadmin/utils/cn"
import type { Approval, Evidence, Execution, Page, Step, Summary } from "@/types"
import { Text, useLoad } from "@/ui"

const ACTIVE = ["PENDING", "RUNNING", "RETRY_WAIT"]

type Timed = Entry & { at: number; stage: Stage }

interface Data { run: Execution; steps: Step[]; summary: Summary; evidence: Evidence[]; approvals: Approval[] }

// What PILOT found when it looked in the application to see whether a change was already there.
const CHECKED: Record<string, string> = {
  ABSENT: "Checked first: the change was not there yet.",
  COMMITTED: "Checked: the change was already there, so it was not repeated.",
  CONFLICT: "Checked: something different was there, so nothing was overwritten.",
  INDETERMINATE: "PILOT could not check whether the change was there.",
}

function stepEntry(step: Step, data: Data): Timed {
  const [, application] = STEPS[step.step_id] ?? []
  const writes = WRITES.includes(step.step_id)
  const done = step.state === "SUCCEEDED"
  const mark: Mark = done ? (writes ? "write" : "done") : step.state === "FAILED" ? (isFailure(step.error_category) ? "fail" : "stop") : step.state === "AWAITING_APPROVAL" ? "wait" : "plain"
  const where = application ? (writes ? `Writes to the ${application}.` : `Reads from the ${application}.`) : "PILOT checks this itself."
  const checks = data.summary.reconciliation.filter((r) => r.step_id === step.step_id)
  const evidence = data.evidence.filter((e) => e.step_id === step.step_id)
  return {
    key: step.step_id,
    mark,
    title: stepTitle(step.step_id),
    detail: (
      <>
        {where}
        {!done && ` ${step.state === "FAILED" ? (isFailure(step.error_category) ? "This step failed." : "Stopped here.") : `${humanize(step.state)}.`}`}
        {step.attempt_count > 1 && ` Took ${step.attempt_count} attempts.`}
        {checks.map((r, i) => <div key={i}>{CHECKED[r.determination] ?? `Checked again before writing: ${humanize(r.determination).toLowerCase()}.`}</div>)}
      </>
    ),
    at: moment(step.updated_at),
    stage: stageOf(step.step_id),
    time: clock(step.updated_at),
    more: (
      <Technical>
        <Fields value={{ step: step.step_id, state: step.state, attempts: step.attempt_count, ...(step.error_category && { error: step.error_category }), ...(step.output && Object.keys(step.output).length > 0 && { output: step.output }), ...(evidence.length > 0 && { evidence: evidence.map((e) => e.summary) }) }} />
      </Technical>
    ),
  }
}

function decision(approval: Approval): Timed {
  const who = decider(approval.decided_by_name)
  const rejected = approval.status === "REJECTED"
  return {
    key: `approval-${approval.id}`,
    mark: approval.status === "CONSUMED" ? "person" : "stop",
    title: approval.status === "EXPIRED" ? "Nobody decided in time" : <>{rejected ? "Rejected" : "Approved"} by <Text>{who}</Text></>,
    detail: approval.reason ? <>Reason: <Text>{approval.reason}</Text></> : undefined,
    at: moment(approval.decided_at ?? approval.expires_at),
    stage: "Approve",
    time: approval.decided_at ? clock(approval.decided_at) : undefined,
  }
}

function entries(data: Data): { timed: Timed[]; shown: Entry[]; skipped: Step[] } {
  const { run, steps, approvals } = data
  const decided = approvals.filter((a) => ["CONSUMED", "REJECTED", "EXPIRED"].includes(a.status))
  const timed = [...steps.filter((s) => s.state !== "SKIPPED").map((step) => stepEntry(step, data)), ...decided.map(decision)]
  const shown: Entry[] = [...timed].sort((a, b) => a.at - b.at)
  if (run.state === "AWAITING_APPROVAL") shown.push({ key: "waiting", mark: "wait", title: "Waiting for a person to decide", detail: "The protected action has not happened." })
  else if (!ACTIVE.includes(run.state)) {
    const result = resultOf(run.output)
    const mark: Mark = run.state === "SUCCEEDED" ? "done" : run.state === "CANCELLED" ? "plain" : run.state === "RECONCILIATION_REQUIRED" ? "wait" : isFailure(run.error_category) ? "fail" : "stop"
    shown.push({ key: "outcome", mark, title: brief(run.state, result, run.error_category), detail: explain(run.state, result, run.error_category), time: run.finished_at ? clock(run.finished_at) : undefined })
  }
  return { timed: timed.sort((a, b) => a.at - b.at), shown, skipped: steps.filter((s) => s.state === "SKIPPED") }
}

function Fact({ label, value, note }: { label: string; value: React.ReactNode; note?: React.ReactNode }) {
  return (
    <div className="min-w-0 rounded-lg border border-line bg-raised px-4 py-3">
      <dt className="text-xs text-soft">{label}</dt>
      <dd className="mt-1 text-lg font-bold wrap-break-word text-ink tabular-nums sm:text-heading-six">{value}</dd>
      {note && <dd className="text-xs text-soft">{note}</dd>}
    </div>
  )
}

/** The steps under their stage, closed until asked for. Within a stage they are in time order. */
function Stages({ timed, run }: { timed: Timed[]; run: Execution }) {
  if (timed.length === 0) return null
  // Where in the run each step happened, like a trace: the same scale for every stage.
  const from = Math.min(...timed.map((t) => t.at))
  const length = Math.max(...timed.map((t) => t.at), from + 1) - from
  return (
    <ul className="flex flex-col gap-2">
      {STAGES.map((stage) => {
        const mine = timed.filter((t) => t.stage === stage)
        if (mine.length === 0) return null
        const bad = mine.find((t) => t.mark === "fail" || t.mark === "stop" || t.mark === "wait")
        const writes = mine.filter((t) => t.mark === "write").length
        const first = mine.find((t) => t.time)?.time
        return (
          <li key={stage} className="rounded-lg border border-line">
            {/* A stage that stopped the run is open, so that the reason is in view. */}
            <Collapsible defaultOpen={bad !== undefined && run.state !== "SUCCEEDED"}>
              <CollapsibleTrigger className="group flex w-full items-center gap-3 rounded-lg px-4 py-3 text-left hover:bg-raised">
                <span className="w-44 min-w-0 shrink-0">
                  <span className="block text-sm font-semibold text-ink">{stage}</span>
                  <span className="block truncate text-xs text-soft">
                    {stage === "Approve" ? mine[0]!.title : `${mine.length} ${mine.length === 1 ? "step" : "steps"}${writes ? `, ${writes} ${writes === 1 ? "change" : "changes"} made` : ""}`}
                  </span>
                </span>
                <svg className="hidden h-4 min-w-0 flex-1 sm:block" role="img" aria-label={`When the ${stage.toLowerCase()} steps ran`}>
                  <rect y="7" width="100%" height="2" rx="1" fill="var(--line)" />
                  {mine.map((t) => (
                    <rect key={t.key} x={`${((t.at - from) / length) * 98}%`} y="2" width="4" height="12" rx="2" fill={t.mark === "fail" ? "var(--bad)" : t.mark === "stop" ? "var(--warn)" : t.mark === "write" || t.mark === "person" || t.mark === "wait" ? "#6172f3" : "var(--ok)"} />
                  ))}
                </svg>
                <span className="ms-auto shrink-0 text-xs text-soft tabular-nums">{first}</span>
                <ChevronDownIcon aria-hidden className="size-4 shrink-0 text-soft group-data-panel-open:rotate-180" />
              </CollapsibleTrigger>
              <CollapsibleContent>
                <div className="border-t border-line px-4 py-4"><Timeline entries={mine} /></div>
              </CollapsibleContent>
            </Collapsible>
          </li>
        )
      })}
    </ul>
  )
}

function ApprovalPanel({ approval, mayReview }: { approval: Approval; mayReview: boolean }) {
  const pending = approval.status === "PENDING"
  const word = { PENDING: "Waiting for a decision", CONSUMED: "Approved", REJECTED: "Rejected", EXPIRED: "Nobody decided in time" }[approval.status] ?? humanize(approval.status)
  return (
    <Panel title="Approval" note={approval.requires_distinct ? "The person who submitted the run cannot decide it." : undefined}>
      <p className="flex items-center justify-between gap-3">
        <span className="text-sm font-semibold text-ink">{word}{approval.decided_by_name && <> by <Text>{decider(approval.decided_by_name)}</Text></>}</span>
        <span className="text-xs text-soft">{pending ? remaining(approval.expires_at, Date.now()) : when(approval.decided_at)}</span>
      </p>
      {approval.reason && <blockquote className="rounded-lg bg-raised px-3 py-2 text-sm text-ink"><Text>{approval.reason}</Text></blockquote>}
      {pending && mayReview && <a className={cn(buttonVariants({ size: "sm" }), "w-fit")} href={`#/approvals/${approval.id}`}>Review</a>}
    </Panel>
  )
}

export function RunDetail({ id, can }: { id: string; can: (p: string) => boolean }) {
  const approvalsAllowed = can("approval.read")
  const load = useCallback(async (): Promise<Data> => {
    const base = `/v1/executions/${encodeURIComponent(id)}`
    const run = await api<Execution>(base)
    // The inbox lists requests by state, newest first: this run's decision is looked for in the latest hundred of each.
    const lists = approvalsAllowed ? await Promise.all(["PENDING", "CONSUMED", "REJECTED", "EXPIRED"].map((s) => api<Page<Approval>>(`/v1/inbox/approvals?limit=100&status=${s}`))) : []
    return {
      run,
      steps: (await api<{ steps: Step[] }>(`${base}/steps`)).steps,
      summary: await api<Summary>(`${base}/summary`),
      evidence: await api<Evidence[]>(`${base}/evidence`),
      approvals: lists.flatMap((page) => page.items).filter((a) => a.execution_id === id),
    }
  }, [id, approvalsAllowed])
  const state = useLoad(load)
  const [problem, setProblem] = useState("")
  const running = state.data !== undefined && ACTIVE.includes(state.data.run.state)
  const { reload } = state
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(reload, 2000)
    return () => window.clearInterval(timer)
  }, [running, reload])

  const cancel = async () => {
    setProblem("")
    try {
      await api(`/v1/executions/${encodeURIComponent(id)}/cancel`, { method: "POST" })
      reload()
    } catch (e) {
      setProblem((e as ApiError).message)
    }
  }

  const [view, setView] = useState<"stage" | "time">("stage")

  return (
    <div className="flex w-full flex-col gap-4">
      <a href="#/runs" className="inline-flex w-fit items-center gap-1.5 text-sm font-medium text-soft hover:text-accent-ink">
        <ArrowLeftIcon className="size-4" />
        All runs
      </a>
      <Loaded state={state}>
        {(data) => {
          const { run, steps, summary, approvals } = data
          const { timed, shown, skipped } = entries(data)
          const changes = steps.filter((s) => s.state === "SUCCEEDED" && WRITES.includes(s.step_id)).length
          const approval = approvals[0]
          const finished = !ACTIVE.includes(run.state) && run.state !== "AWAITING_APPROVAL"
          const request = approval?.status ?? (run.state === "AWAITING_APPROVAL" ? "PENDING" : undefined)
          const reached = STAGES.map((stage) => progress(stage, steps, request, finished, run.state === "SUCCEEDED", isFailure(run.error_category)))
          // A run can stop on what a step found without that step failing: the stop belongs to the stage of the last step.
          const halted = run.state === "FAILED" && !reached.some((r) => r === "stopped" || r === "failed") ? timed.at(-1)?.stage : undefined
          const stages = STAGES.map((stage, i) => {
            const n = timed.filter((t) => t.stage === stage).length
            // While a decision is open there is still writing and proving to come, whatever has been done so far.
            const partly = request === "PENDING" && (stage === "Write" || stage === "Verify") && n > 0
            const state = stage === halted ? (isFailure(run.error_category) ? "failed" : "stopped") : partly ? "waiting" : reached[i]!
            const count = stage === "Write" ? `${changes} ${changes === 1 ? "change" : "changes"}` : `${n} ${n === 1 ? "step" : "steps"}`
            const note = partly ? `${count} so far` : state !== "done" ? undefined : stage === "Approve" ? `By ${decider(approval?.decided_by_name)}` : count
            return { stage, state, note }
          })
          const files = documents(steps, approval)
          const elapsed = summary.duration_s ?? (Date.now() - moment(run.created_at)) / 1000
          return (
            <>
              <Card className="gap-6">
                <div className="flex flex-wrap items-start gap-4">
                  <WorkflowIcon id={run.workflow_id} className="size-14 [&_svg]:size-6" />
                  <div className="min-w-0 flex-1">
                    <p className="text-sm text-soft">{workflowName(run.workflow_id)}</p>
                    <div className="flex flex-wrap items-center gap-3">
                      <h2 className="text-heading-four font-bold text-ink"><Text>{run.business_key}</Text></h2>
                      <span data-testid="outcome-state"><StateBadge state={run.state} category={run.error_category} className="px-3 py-1 text-sm" /></span>
                    </div>
                    <p className="mt-1 max-w-3xl text-base text-soft" data-testid="outcome">{explain(run.state, resultOf(run.output), run.error_category)}</p>
                  </div>
                  {can("execution.cancel") && [...ACTIVE, "AWAITING_APPROVAL"].includes(run.state) && <Button variant="outline" size="sm" onClick={cancel}>Cancel run</Button>}
                </div>
                {run.waiting_on && <p className="text-sm text-ink">It is queued behind <a className="text-accent-ink underline underline-offset-4" href={`#/runs/${run.waiting_on.execution_id}`}>another run of the same record</a>.</p>}
                {problem && <p role="alert" className="text-sm text-bad">{problem}</p>}
                <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                  <Fact label={finished ? "Duration" : run.state === "AWAITING_APPROVAL" ? "Open for" : "Running for"} value={span(elapsed)} note={`Started ${when(run.created_at)}`} />
                  <Fact label="Changes made" value={changes} note={changes === 0 ? "Nothing was written" : "In the target systems"} />
                  <Fact label="Approved by"
                    value={approval?.status === "CONSUMED" ? <Text>{approval.decided_by_name}</Text> : approval?.status === "PENDING" ? "Waiting" : approval?.status === "REJECTED" ? "Rejected" : "—"}
                    note={approval?.decided_at ? when(approval.decided_at) : approval ? remaining(approval.expires_at, Date.now()) : "No approval needed"} />
                  <Fact label="Steps" value={steps.filter((s) => s.state === "SUCCEEDED").length} note={skipped.length ? `${skipped.length} not needed` : "All that ran"} />
                </dl>
                <StageProgress stages={stages} />
              </Card>

              <div className="grid items-start gap-4 xl:grid-cols-12">
                <div className="flex min-w-0 flex-col gap-4 xl:col-span-7">
                <Panel title="What PILOT did" note={view === "stage" ? "Steps grouped by stage. Open a stage to see them." : "Every step in the order it happened."}
                  action={
                    <div role="group" aria-label="Order of steps" className="flex shrink-0 rounded-lg border border-line p-0.5">
                      {(["stage", "time"] as const).map((v) => (
                        <button key={v} type="button" aria-pressed={view === v} onClick={() => setView(v)}
                          className={cn("rounded-md px-3 py-1 text-xs font-medium", view === v ? "bg-brand-500 text-white" : "text-soft hover:text-ink")}>
                          {v === "stage" ? "By stage" : "By time"}
                        </button>
                      ))}
                    </div>
                  }>
                  <div data-testid="timeline">
                    {shown.length === 0 ? <Nothing>No step has run yet.</Nothing> : view === "time" ? <Timeline entries={shown} /> : <Stages timed={timed} run={run} />}
                  </div>
                  {skipped.length > 0 && finished && <p className="text-xs text-soft">Not needed: {skipped.map((s) => stepTitle(s.step_id)).join(", ")}.</p>}
                  <Technical>
                    <Fields value={{ run_id: run.id, workflow: run.workflow_id, version: summary.workflow_version, state: run.state, ...(run.error_category && { error: run.error_category }), ...(run.error_message && { recorded: run.error_message }), input: run.input, ...(run.output && { output: run.output }) }} />
                  </Technical>
                </Panel>
                  {approval && <ApprovalPanel approval={approval} mayReview={can("approval.read")} />}
                </div>
                <div className="flex min-w-0 flex-col gap-4 xl:col-span-5">
                  <RecordPanel comparison={compare(run.workflow_id, steps)} />
                  {files.length > 0 && <DocumentsPanel documents={files} approvalId={approval && (can("approval.decide") || can("audit.read")) ? approval.id : undefined} />}
                </div>
              </div>
            </>
          )
        }}
      </Loaded>
    </div>
  )
}
