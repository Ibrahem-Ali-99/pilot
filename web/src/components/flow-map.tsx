import { workflowName } from "@/explain"
import type { Connection } from "@/types"

// Which application each workflow reads from and which one it changes (the published workflow definitions).
const LANES = [
  { workflow: "register_customer", source: ["crm", "CRM"], target: ["portal", "Customer portal"] },
  { workflow: "sync_fulfillment", source: ["warehouse", "Warehouse portal"], target: ["oms", "Order system"] },
  { workflow: "register_supplier", source: ["procurement", "Procurement"], target: ["supplier_portal", "Supplier portal"] },
] as const

const WIDTH = 760
const ROWS = [52, 200, 348]

/** Only what the server says: a connection is active or not. A role that may not read connections sees no claim. */
const status = (connections: Connection[] | undefined, name: string) => {
  if (!connections) return null
  const found = connections.find((c) => c.name === name)
  if (!found) return { text: "Not connected", color: "var(--bad)" }
  return found.status === "active" ? { text: `Active, ${found.kind === "api" ? "API" : "browser"}`, color: "var(--ok)" } : { text: "Disabled", color: "var(--warn)" }
}

function System({ x, y, name, state }: { x: number; y: number; name: string; state: ReturnType<typeof status> }) {
  return (
    <g transform={`translate(${x} ${y - 28})`}>
      <rect width="176" height="56" rx="12" fill="var(--raised)" stroke="var(--line)" />
      <text x="16" y={state ? 24 : 33} fill="var(--ink)" fontSize="14" fontWeight="600">{name}</text>
      {state && (
        <>
          <circle cx="20" cy="40" r="4" fill={state.color} />
          <text x="30" y="44" fill="var(--soft)" fontSize="12">{state.text}</text>
        </>
      )}
    </g>
  )
}

export function FlowMap({ counts, connections }: { counts: Record<string, { runs: number; verified: number }>; connections?: Connection[] }) {
  return (
    <>
    {/* On a phone the drawing would be unreadably small or cut off: the same figures, one lane per row. */}
    <ul aria-label="Records flow from source systems through PILOT into target systems" className="space-y-3 sm:hidden">
      {LANES.map((lane) => {
        const n = counts[lane.workflow] ?? { runs: 0, verified: 0 }
        return (
          <li key={lane.workflow} className="rounded-xl border border-line bg-raised p-3">
            <p className="text-sm font-semibold text-ink">{lane.source[1]} to {lane.target[1]}</p>
            <p className="text-xs text-soft">{workflowName(lane.workflow)}</p>
            <p className="mt-1 text-sm font-medium text-ink tabular-nums">{n.runs} runs, <span className="text-ok">{n.verified} verified</span></p>
          </li>
        )
      })}
    </ul>
    <div className="custom-scrollbar hidden overflow-x-auto sm:block">
      <svg viewBox={`0 0 ${WIDTH} 400`} className="h-auto w-full min-w-[640px]" role="img" aria-label="Records flow from source systems through PILOT into target systems">
        {LANES.map((lane, i) => {
          const y = ROWS[i]!
          const n = counts[lane.workflow] ?? { runs: 0, verified: 0 }
          const into = `M 176 ${y} C 260 ${y}, 240 200, 322 200`
          const out = `M 438 200 C 520 200, 500 ${y}, 584 ${y}`
          const label = i === 2 ? y + 24 : y - 12
          return (
            <g key={lane.workflow}>
              <path d={into} className="flow-track" />
              <path d={out} className="flow-track" />
              {n.runs > 0 && <path d={into} className="flow-pulse" pathLength="100" />}
              {n.verified > 0 && <path d={out} className="flow-pulse flow-pulse-ok" pathLength="100" />}
              <text x="188" y={label} fill="var(--ink)" fontSize="15" fontWeight="700">{n.runs} runs</text>
              <text x="572" y={label} fill="var(--ok)" fontSize="15" fontWeight="700" textAnchor="end">{n.verified} verified</text>
              <text x="88" y={y + 46} fill="var(--soft)" fontSize="12" textAnchor="middle">{workflowName(lane.workflow)}</text>
              <System x={0} y={y} name={lane.source[1]} state={status(connections, lane.source[0])} />
              <System x={584} y={y} name={lane.target[1]} state={status(connections, lane.target[0])} />
            </g>
          )
        })}
        <g transform="translate(322 156)">
          <rect width="116" height="88" rx="18" fill="#465fff" />
          <rect x="-6" y="-6" width="128" height="100" rx="22" fill="none" stroke="#465fff" strokeOpacity="0.35" strokeWidth="2" />
          <text x="58" y="45" textAnchor="middle" fill="#ffffff" fontSize="20" fontWeight="700" letterSpacing="1">PILOT</text>
          <text x="58" y="66" textAnchor="middle" fill="#ffffff" fontSize="12">reads back</text>
        </g>
      </svg>
    </div>
    </>
  )
}
