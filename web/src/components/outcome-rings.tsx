import { WorkflowIcon } from "@/components/workflow-icon"
import { workflowName } from "@/explain"
import { outcomeOf, OUTCOMES } from "@/lib/outcome"
import type { Run } from "@/types"

/** One ring per workflow, outermost first, each split by how its runs ended. */
export function OutcomeRings({ runs }: { runs: Run[] }) {
  const workflows = [...new Set(runs.map((r) => r.workflow_id))].sort()
  const verified = runs.filter((r) => r.state === "SUCCEEDED").length
  return (
    <>
      <div className="relative mx-auto size-48">
        <svg viewBox="0 0 120 120" className="size-full -rotate-90" role="img" aria-label="Outcomes of each workflow's runs">
          {workflows.map((id, ring) => {
            const mine = runs.filter((r) => r.workflow_id === id)
            const radius = 55 - ring * 9
            let start = 0
            return OUTCOMES.map((o) => {
              const n = mine.filter((r) => outcomeOf(r) === o.key).length
              if (n === 0) return null
              const share = (n / mine.length) * 100
              const from = start
              start += share
              return (
                <circle key={id + o.key} cx="60" cy="60" r={radius} fill="none" stroke={o.color} strokeWidth="6" pathLength="100"
                  strokeDasharray={`${Math.max(share - 0.8, 0.5)} ${100 - share + 0.8}`} strokeDashoffset={-from}>
                  <title>{`${workflowName(id)}: ${n} ${o.label.toLowerCase()}`}</title>
                </circle>
              )
            })
          })}
        </svg>
        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-2xl font-bold text-ink tabular-nums">{verified}</span>
          <span className="text-xs text-soft">of {runs.length} verified</span>
        </div>
      </div>
      <ul className="flex flex-col gap-2">
        {workflows.map((id, ring) => {
          const mine = runs.filter((r) => r.workflow_id === id)
          return (
            <li key={id} className="flex items-center gap-3 text-sm">
              <WorkflowIcon id={id} className="size-8" />
              <span className="min-w-0 flex-1">
                <span className="block truncate font-medium text-ink">{workflowName(id)}</span>
                <span className="block text-xs text-soft">{["Outer", "Middle", "Inner"][ring] ?? "Next"} ring</span>
              </span>
              <span className="text-ink tabular-nums">{mine.filter((r) => r.state === "SUCCEEDED").length}<span className="text-soft"> / {mine.length}</span></span>
            </li>
          )
        })}
      </ul>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-soft">
        {OUTCOMES.filter((o) => runs.some((r) => outcomeOf(r) === o.key)).map((o) => (
          <li key={o.key} className="flex items-center gap-1.5">
            <svg aria-hidden width="8" height="8"><circle cx="4" cy="4" r="4" fill={o.color} /></svg>
            {o.label} {runs.filter((r) => outcomeOf(r) === o.key).length}
          </li>
        ))}
      </ul>
    </>
  )
}
