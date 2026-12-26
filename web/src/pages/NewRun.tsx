import { useState, type FormEvent } from "react"

import { api, type ApiError } from "@/api"
import { Label, Notice, Select } from "@/components/kit"
import { Panel } from "@/components/panel"
import { WorkflowIcon } from "@/components/workflow-icon"
import { workflowName } from "@/explain"
import { Button } from "@/tailadmin/ui/button"

// Records held by the source applications (scripts/pilot_demo.py). What happens depends on the data as it is now.
const RECORDS = [
  { workflow: "register_customer", field: "customer_id", path: "CRM to customer portal", records: [["SRC-7001", "a new customer"], ["SRC-7025", "already in the portal"], ["SRC-7027", "not approved in the CRM"], ["SRC-7029", "conflicting record"]] },
  { workflow: "sync_fulfillment", field: "order_id", path: "Warehouse portal to order system", records: [["ORD-70001", "fully shipped"], ["ORD-70023", "partly shipped"], ["ORD-70029", "nothing shipped"], ["ORD-70037", "over-shipped"]] },
  { workflow: "register_supplier", field: "supplier_id", path: "Procurement to supplier portal", records: [["SUP-7001", "new, needs approval"], ["SUP-7023", "a document is missing"], ["SUP-7027", "tax number in use"], ["SUP-7029", "not approved"]] },
] as const

function Starter({ spec }: { spec: (typeof RECORDS)[number] }) {
  const [value, setValue] = useState<string>(spec.records[0][0])
  const [problem, setProblem] = useState("")
  const [busy, setBusy] = useState(false)
  const start = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setProblem("")
    try {
      const run = await api<{ id: string }>("/v1/executions", { method: "POST", body: { workflow_id: spec.workflow, input: { [spec.field]: value }, idempotency_key: `ui-${value}-${crypto.randomUUID()}` } })
      window.location.hash = `#/runs/${run.id}`
    } catch (e) {
      setProblem((e as ApiError).message)
      setBusy(false)
    }
  }
  return (
    <Panel title={workflowName(spec.workflow)} note={spec.path} action={<WorkflowIcon id={spec.workflow} />}>
      <form onSubmit={start} className="flex flex-col gap-4">
        <div>
          <Label htmlFor={spec.workflow}>Record</Label>
          <Select id={spec.workflow} value={value} onChange={(e) => setValue(e.target.value)}>
            {spec.records.map(([id, what]) => <option key={id} value={id}>{id}, {what}</option>)}
          </Select>
        </div>
        <Button type="submit" disabled={busy}>Start run</Button>
        {problem && <Notice tone="bad" role="alert">{problem}</Notice>}
      </form>
    </Panel>
  )
}

export function NewRun() {
  return (
    <>
      <p className="text-sm text-soft">Choose a record. PILOT reads it, checks it, enters it and reads it back, and you can watch each step.</p>
      <div className="grid items-start gap-4 lg:grid-cols-3">{RECORDS.map((s) => <Starter key={s.workflow} spec={s} />)}</div>
    </>
  )
}
