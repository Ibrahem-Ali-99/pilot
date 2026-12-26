/** Times arrive as PostgreSQL text ("2026-01-02 10:00:00.1+00"). */
export const moment = (value: string | null | undefined) =>
  value ? new Date(value.replace(" ", "T").replace(/\+00$/, "+00:00")).getTime() : Number.NaN

export function span(seconds: number | null | undefined) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "—"
  if (seconds < 60) return `${seconds.toFixed(1)} s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`
  return `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`
}

export function ago(value: string, now: number) {
  const s = Math.max(0, Math.round((now - moment(value)) / 1000))
  if (s < 60) return "just now"
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}

export function remaining(until: string, now: number) {
  const s = Math.floor((moment(until) - now) / 1000)
  if (s <= 0) return "Expired"
  if (s < 3600) return `${Math.max(1, Math.floor(s / 60))} min left`
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min left`
}

export function median(values: number[]) {
  if (values.length === 0) return null
  const sorted = [...values].sort((a, b) => a - b)
  const middle = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[middle]! : (sorted[middle - 1]! + sorted[middle]!) / 2
}

/** The time alone for today, the day as well otherwise. */
export function shortly(value: string) {
  const date = new Date(moment(value))
  const today = date.toDateString() === new Date().toDateString()
  return date.toLocaleString(undefined, today ? { hour: "numeric", minute: "2-digit" } : { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
}
