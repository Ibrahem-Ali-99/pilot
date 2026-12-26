import { ClockIcon } from "lucide-react"
import { useCallback, useState } from "react"

import { api, type ApiError } from "@/api"
import { DocumentViewer, type Doc } from "@/components/document-viewer"
import { Fields, Technical } from "@/components/fields"
import { Facts, FIELD, Label, Notice, Segmented } from "@/components/kit"
import { Loaded, Nothing } from "@/components/load"
import { Panel } from "@/components/panel"
import { Value } from "@/components/run-record"
import { WorkflowIcon } from "@/components/workflow-icon"
import { humanize, when, workflowName } from "@/explain"
import { decider } from "@/lib/people"
import { moment, remaining } from "@/lib/time"
import { Button } from "@/tailadmin/ui/button"
import { cn } from "@/tailadmin/utils/cn"
import type { Approval, Page } from "@/types"
import { Text, useLoad } from "@/ui"

const isDocuments = (value: unknown): value is Doc[] => Array.isArray(value) && value.length > 0 && value.every((d) => typeof d === "object" && d !== null && "sha256" in d && "size" in d)
const STATUSES: Record<string, string> = { PENDING: "Waiting", CONSUMED: "Approved", REJECTED: "Rejected", EXPIRED: "Expired" }

// Names that would read as PILOT's own state if shown as they are stored.
const LABELS: Record<string, string> = { approval_status: "Status in procurement", supplier_id: "Supplier number", tax_id: "Tax number", legal_name: "Legal name" }

// The order a person reads a record in; anything else follows as it is stored.
const ORDER = ["supplier_id", "legal_name", "trading_name", "tax_id", "country", "contact_name", "email", "phone", "address"]
const rank = (key: string) => (ORDER.includes(key) ? ORDER.indexOf(key) : ORDER.length)

const facts = (value: Record<string, unknown>) =>
  Object.entries(value).filter(([key]) => key !== "tenant").sort(([a], [b]) => rank(a) - rank(b))
    .map(([key, item]): [string, React.ReactNode] => [LABELS[key] ?? humanize(key), typeof item === "string" ? <Value key={key}>{item}</Value> : <Text key={key}>{item}</Text>])

/** The request side by side: what is to be entered, the files it rests on, and the decision. */
function Request({ approval, can, at, onDecided }: { approval: Approval; can: (p: string) => boolean; at: number; onDecided: (message: string) => void }) {
  const [reason, setReason] = useState("")
  const [problem, setProblem] = useState("")
  const [confirm, setConfirm] = useState<"approve" | "reject">()
  const [busy, setBusy] = useState(false)
  const mayOpen = can("approval.decide") || can("audit.read")
  const pending = approval.status === "PENDING"
  const { bound = {}, fields, body, display_shortened } = approval.payload
  const documents = Object.values(bound).find(isDocuments)
  const record = Object.entries(bound).find(([key]) => /\.output\.(supplier|customer|order)$/.test(key))?.[1] as Record<string, unknown> | undefined
  const ask = (verb: "approve" | "reject") => {
    if (!reason.trim()) return setProblem("Write a short reason first.")
    setProblem("")
    setConfirm(verb)
  }
  const decide = async () => {
    const verb = confirm
    if (!verb) return
    setBusy(true)
    setConfirm(undefined)
    try {
      await api(`/v1/approvals/${encodeURIComponent(approval.id)}/${verb}`, { method: "POST", body: { reason: reason.trim() } })
      onDecided(`${approval.business_key} ${verb === "approve" ? "approved" : "rejected"}.`)
    } catch (e) {
      setProblem((e as ApiError).message)
      setBusy(false)
    }
  }
  return (
    <section aria-label={`Request ${approval.business_key}`} className="grid items-start gap-4 lg:grid-cols-2 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)_minmax(16rem,0.75fr)]">
      <Panel title="Record" note={<><Text>{approval.business_key}</Text>, {workflowName(approval.workflow_id).toLowerCase()}</>}>
        {!mayOpen ? <Notice>Only approvers and auditors see what is in a request.</Notice> : (
          <>
            {display_shortened && <Notice>At least one value is too long to show in full. Approving covers the full value.</Notice>}
            {record ? <Facts items={facts(record)} /> : <Nothing>No record is attached.</Nothing>}
            {fields && Object.keys(fields).length > 0 && <><h3 className="text-sm font-semibold text-ink">Values to be entered</h3><Facts items={facts(fields)} /></>}
            {body && Object.keys(body).length > 0 && <><h3 className="text-sm font-semibold text-ink">Values to be sent</h3><Facts items={facts(body)} /></>}
          </>
        )}
      </Panel>

      <Panel title="Documents" note={documents ? `${documents.length} files PILOT checked` : "The files the request rests on"} className="lg:order-none">
        {!mayOpen ? <Notice>Only approvers and auditors can open documents.</Notice>
          : documents ? <DocumentViewer key={approval.id} approvalId={approval.id} documents={documents} /> : <Nothing>No documents.</Nothing>}
      </Panel>

      <Panel title="Decision" note={approval.requires_distinct ? "The person who submitted the run cannot decide it." : "One decision, once."} className="lg:col-span-2 xl:sticky xl:top-24 xl:col-span-1">
        <p className="text-sm text-soft">Approving lets PILOT carry out the last step in the {humanize(approval.connection).toLowerCase()}, once. Rejecting stops the run.</p>
        {pending ? (
          <p className="flex items-center gap-2 text-sm font-medium text-ink"><ClockIcon aria-hidden className="size-4 text-accent-ink" />{remaining(approval.expires_at, at)}</p>
        ) : (
          <Facts items={[
            ["Outcome", STATUSES[approval.status] ?? humanize(approval.status)],
            ...(approval.decided_by_name ? [["By", <Text key="by">{decider(approval.decided_by_name)}</Text>] as [string, React.ReactNode]] : []),
            ...(approval.decided_at ? [["When", when(approval.decided_at)] as [string, React.ReactNode]] : []),
            ...(approval.reason ? [["Reason", <Text key="why">{approval.reason}</Text>] as [string, React.ReactNode]] : []),
          ]} />
        )}
        {pending && (can("approval.decide") ? (
          <div className="flex flex-col gap-3">
            <div>
              <Label htmlFor="reason">Reason for your decision</Label>
              <textarea id="reason" className={cn(FIELD, "h-20 py-2")} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} />
            </div>
            {problem && <Notice tone="bad" role="alert">{problem}</Notice>}
            {confirm ? (
              <div role="alertdialog" aria-label={`${confirm === "approve" ? "Approve" : "Reject"} ${approval.business_key}?`} className="flex flex-col gap-3 rounded-xl border border-brand-500 bg-brand-500/10 p-3">
                <p className="text-sm text-ink">{confirm === "approve" ? "PILOT will carry out the step. This cannot be undone here." : "The step will not be carried out and the run stops."}</p>
                <div className="flex gap-2">
                  <Button variant={confirm === "approve" ? "default" : "destructive"} size="sm" onClick={decide} autoFocus>Confirm {confirm === "approve" ? "approval" : "rejection"}</Button>
                  <Button variant="outline" size="sm" onClick={() => setConfirm(undefined)}>Cancel</Button>
                </div>
              </div>
            ) : (
              <div className="flex gap-2">
                <Button className="flex-1" onClick={() => ask("approve")} disabled={busy}>Approve</Button>
                <Button className="flex-1" variant="outline" onClick={() => ask("reject")} disabled={busy}>Reject</Button>
              </div>
            )}
          </div>
        ) : <Notice>Your role can read this request but cannot decide it.</Notice>)}
        <a href={`#/runs/${approval.execution_id}`} className="text-sm font-medium text-accent-ink hover:underline">Open the run</a>
        <Technical><Fields value={{ operation: approval.operation, rule: approval.policy, request_id: approval.id, run_id: approval.execution_id }} /></Technical>
      </Panel>
    </section>
  )
}

export function Approvals({ can, selected }: { can: (p: string) => boolean; selected?: string }) {
  const [status, setStatus] = useState("PENDING")
  const [done, setDone] = useState("")
  const [open, setOpen] = useState(selected)
  const load = useCallback(async () => ({ page: await api<Page<Approval>>(`/v1/inbox/approvals?limit=100&status=${status}`), at: Date.now() }), [status])
  const state = useLoad(load)
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented label="Requests shown" value={status} onChange={(value) => { setStatus(value); setOpen(undefined); setDone("") }} options={Object.entries(STATUSES).map(([value, label]) => ({ value, label }))} />
        <Button variant="outline" size="sm" onClick={state.reload}>Refresh</Button>
      </div>
      {done && <Notice tone="good" role="status">{done}</Notice>}
      <Loaded state={state}>
        {({ page, at }) => {
          const items = [...page.items].sort((a, b) => status === "PENDING" ? moment(a.expires_at) - moment(b.expires_at) || a.business_key.localeCompare(b.business_key) : moment(b.decided_at ?? b.expires_at) - moment(a.decided_at ?? a.expires_at))
          const current = items.find((a) => a.id === open) ?? items[0]
          if (!current) return <Nothing>No requests here.</Nothing>
          return (
            <>
              <ul aria-label="Requests" className="custom-scrollbar flex gap-3 overflow-x-auto pb-1">
                {items.map((a) => (
                  <li key={a.id} className="shrink-0">
                    <button type="button" aria-current={a.id === current.id} onClick={() => setOpen(a.id)}
                      className={cn("flex w-64 items-center gap-3 rounded-xl border bg-panel p-3 text-left", a.id === current.id ? "border-brand-500 ring-3 ring-brand-500/20" : "border-line hover:border-brand-500/60")}>
                      <WorkflowIcon id={a.workflow_id} />
                      <span className="min-w-0">
                        <span className="block truncate text-sm font-semibold text-ink"><Text>{a.business_key}</Text></span>
                        <span className="block truncate text-xs text-soft">{a.status === "PENDING" ? remaining(a.expires_at, at) : `${STATUSES[a.status] ?? a.status}, ${when(a.decided_at ?? a.expires_at)}`}</span>
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
              <Request key={current.id} approval={current} can={can} at={at} onDecided={(message) => { setOpen(undefined); setDone(message); state.reload() }} />
            </>
          )
        }}
      </Loaded>
    </>
  )
}
