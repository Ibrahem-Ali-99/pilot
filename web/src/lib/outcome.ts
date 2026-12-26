import { isFailure } from "@/explain"
import { moment } from "@/lib/time"
import type { Run } from "@/types"

// Colours are given to the charts directly: the security policy refuses the style element a CSS theme would need.
export const OUTCOMES = [
  { key: "verified", label: "Verified", color: "#12b76a" },
  { key: "stopped", label: "Stopped on purpose", color: "#f79009" },
  { key: "failed", label: "Failed", color: "#f04438" },
  { key: "waiting", label: "Waiting for a person", color: "#6172f3" },
  { key: "other", label: "Cancelled or running", color: "#98a2b3" },
] as const
export type Outcome = (typeof OUTCOMES)[number]["key"]

export const outcomeOf = (run: Run): Outcome =>
  run.state === "SUCCEEDED" ? "verified"
    : run.state === "FAILED" ? (isFailure(run.error_category) ? "failed" : "stopped")
      : run.state === "AWAITING_APPROVAL" || run.state === "RECONCILIATION_REQUIRED" ? "waiting"
        : "other"

const MINUTE = 60_000
/** Equal steps of time from the first run to the last, sized so that there are never too many to read. Empty steps stay. */
export function overTime(runs: Run[]) {
  if (runs.length === 0) return []
  const times = runs.map((r) => moment(r.created_at))
  const first = Math.min(...times)
  const last = Math.max(...times)
  const step = [MINUTE / 6, MINUTE / 4, MINUTE / 2, MINUTE, 5 * MINUTE, 15 * MINUTE, 60 * MINUTE, 6 * 60 * MINUTE, 24 * 60 * MINUTE, 7 * 24 * 60 * MINUTE]
    .find((s) => (last - first) / s < 8) ?? 30 * 24 * 60 * MINUTE
  const start = Math.floor(first / step) * step
  const buckets = Array.from({ length: Math.floor((last - start) / step) + 1 }, (_, i) => ({ start: start + i * step, step, runs: [] as Run[] }))
  runs.forEach((run, i) => buckets[Math.floor((times[i]! - start) / step)]!.runs.push(run))
  return buckets
}
