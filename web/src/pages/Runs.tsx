import { useCallback, useState, type FormEvent } from "react"

import { api } from "@/api"
import { FIELD, Label, Segmented, Select } from "@/components/kit"
import { Loaded } from "@/components/load"
import { Panel } from "@/components/panel"
import { RunTable } from "@/components/run-table"
import { stateLabel, WORKFLOWS } from "@/explain"
import { Button } from "@/tailadmin/ui/button"
import type { Page, Run, Statistics } from "@/types"
import { useLoad } from "@/ui"

const COMMON = ["SUCCEEDED", "AWAITING_APPROVAL", "FAILED"]
const OTHER = ["PENDING", "RUNNING", "RETRY_WAIT", "RECONCILIATION_REQUIRED", "CANCELLED"]
const SIZE = 25

export function Runs() {
  const [filter, setFilter] = useState({ workflow_id: "", state: "", business_key: "" })
  const [offset, setOffset] = useState(0)
  const load = useCallback(async () => {
    const query = new URLSearchParams({ limit: String(SIZE), offset: String(offset) })
    Object.entries(filter).forEach(([k, v]) => v && query.set(k, v))
    const [page, stats] = await Promise.all([api<Page<Run>>(`/v1/history?${query}`), api<Statistics>("/v1/statistics")])
    return { page, stats }
  }, [filter, offset])
  const state = useLoad(load)
  const change = (next: Partial<typeof filter>) => {
    setOffset(0)
    setFilter((f) => ({ ...f, ...next }))
  }
  const search = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    change({ business_key: String(new FormData(event.currentTarget).get("business_key")).trim().toUpperCase() })
  }
  const counted = state.data?.stats.workflows.filter((w) => !filter.workflow_id || w.workflow_id === filter.workflow_id)
  const count = (name: string) => counted?.reduce((sum, w) => sum + (name ? (w.states[name] ?? 0) : w.total), 0)
  const shown = ["", ...COMMON, ...OTHER.filter((s) => count(s) || filter.state === s)]
  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <Segmented label="State" value={filter.state} onChange={(value) => change({ state: value })} options={shown.map((s) => ({ value: s, label: s ? stateLabel(s)[0] : "All", count: count(s) }))} />
        <form className="flex flex-wrap items-end gap-3" onSubmit={search}>
          <div className="w-56">
            <Label htmlFor="workflow_id">Workflow</Label>
            <Select id="workflow_id" value={filter.workflow_id} onChange={(e) => change({ workflow_id: e.target.value })}>
              <option value="">All workflows</option>
              {Object.entries(WORKFLOWS).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </Select>
          </div>
          <div className="w-48">
            <Label htmlFor="business_key">Record, exactly</Label>
            <input id="business_key" name="business_key" className={FIELD} placeholder="SRC-7001" />
          </div>
          <Button type="submit">Find</Button>
        </form>
      </div>
      <Loaded state={state}>
        {({ page }) => (
          <Panel title="Runs" note={page.total === 0 ? "Nothing matches." : `${page.offset + 1} to ${page.offset + page.items.length} of ${page.total}, newest first`}
            action={<Button variant="outline" size="sm" onClick={state.reload}>Refresh</Button>}>
            <RunTable runs={page.items} wide />
            <div className="flex justify-end gap-2">
              <Button variant="outline" size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - SIZE))}>Newer</Button>
              <Button variant="outline" size="sm" disabled={offset + page.items.length >= page.total} onClick={() => setOffset(offset + SIZE)}>Older</Button>
            </div>
          </Panel>
        )}
      </Loaded>
    </>
  )
}
