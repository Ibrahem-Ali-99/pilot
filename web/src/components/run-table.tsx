import { Nothing } from "@/components/load"
import { StateBadge } from "@/components/state-badge"
import { WorkflowIcon } from "@/components/workflow-icon"
import { brief, workflowName } from "@/explain"
import { shortly, span } from "@/lib/time"
import { Table, TableBody, TableCell, TableHeader, TableRow } from "@/tailadmin/ui/table"
import type { Run } from "@/types"
import { Text } from "@/ui"

const HEAD = "py-2.5 pe-4 text-start text-xs font-medium text-soft"
const CELL = "py-2.5 pe-4 align-middle text-sm whitespace-nowrap text-soft"

/** `wide` is for a table that has the whole page: it keeps the reading of each run where a narrow one drops it. */
export function RunTable({ runs, wide = false }: { runs: Run[]; wide?: boolean }) {
  const reading = wide ? "hidden md:table-cell" : "hidden md:table-cell xl:hidden 2xl:table-cell"
  if (runs.length === 0) return <Nothing>No runs match.</Nothing>
  return (
    <div className="custom-scrollbar overflow-x-auto">
      <Table>
        <TableHeader className="border-b border-line">
          <TableRow>
            <TableCell isHeader className={HEAD}>Record</TableCell>
            <TableCell isHeader className={HEAD}>Status</TableCell>
            <TableCell isHeader className={`${HEAD} ${reading}`}>What happened</TableCell>
            <TableCell isHeader className={`${HEAD} hidden sm:table-cell`}>Duration</TableCell>
            <TableCell isHeader className={`${HEAD} hidden lg:table-cell`}>Started</TableCell>
          </TableRow>
        </TableHeader>
        <TableBody className="divide-y divide-line">
          {runs.map((run) => (
            <TableRow key={run.id} className="hover:bg-raised">
              <TableCell className={CELL}>
                <span className="flex items-center gap-3">
                  <span className="hidden sm:block"><WorkflowIcon id={run.workflow_id} /></span>
                  <span>
                    <a href={`#/runs/${run.id}`} className="font-semibold text-ink hover:text-accent-ink"><Text>{run.business_key}</Text></a>
                    <span className="block text-xs">{workflowName(run.workflow_id)}</span>
                  </span>
                </span>
              </TableCell>
              <TableCell className={CELL}><StateBadge state={run.state} category={run.error_category} /></TableCell>
              <TableCell className={`${CELL} ${reading}`}>{brief(run.state, run.result, run.error_category)}</TableCell>
              <TableCell className={`${CELL} hidden tabular-nums sm:table-cell`}>{span(run.duration_s)}</TableCell>
              <TableCell className={`${CELL} hidden lg:table-cell`}>{shortly(run.created_at)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}
