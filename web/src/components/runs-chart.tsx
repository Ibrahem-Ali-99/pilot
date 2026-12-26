import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts"

import { outcomeOf, OUTCOMES, overTime } from "@/lib/outcome"
import type { Run } from "@/types"

export function RunsOverTime({ runs }: { runs: Run[] }) {
  const data = overTime(runs).map((b) => ({
    time: new Date(b.start).toLocaleString(undefined, b.step < MINUTE ? { hour: "numeric", minute: "2-digit", second: "2-digit" } : b.step < DAY ? { hour: "2-digit", minute: "2-digit" } : { month: "short", day: "numeric" }),
    ...Object.fromEntries(OUTCOMES.map((o) => [o.key, b.runs.filter((r) => outcomeOf(r) === o.key).length])),
  }))
  return (
    <div className="h-64 w-full" role="img" aria-label="Chart of runs over time by outcome">
      <ResponsiveContainer width="100%" height="100%" initialDimension={{ width: 1, height: 1 }}>
        <BarChart data={data} margin={{ left: -28, right: 0, top: 4 }}>
          <CartesianGrid vertical={false} stroke="var(--line)" />
          <XAxis dataKey="time" tickLine={false} axisLine={false} tick={{ fontSize: 12, fill: "var(--soft)" }} minTickGap={24} />
          <YAxis allowDecimals={false} tickLine={false} axisLine={false} tick={{ fontSize: 12, fill: "var(--soft)" }} />
          <Tooltip cursor={{ fill: "#98a2b3", fillOpacity: 0.12 }} contentStyle={{ background: "var(--raised)", border: "1px solid var(--line)", borderRadius: 8, color: "var(--ink)" }} itemStyle={{ color: "var(--ink)" }} />
          {OUTCOMES.map((o) => <Bar key={o.key} dataKey={o.key} name={o.label} stackId="runs" fill={o.color} maxBarSize={28} isAnimationActive={false} />)}
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}
const MINUTE = 60_000
const DAY = 24 * 60 * MINUTE
