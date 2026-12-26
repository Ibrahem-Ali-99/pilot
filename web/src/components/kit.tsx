import type { ComponentProps, ReactNode } from "react"

import { ChevronDownIcon } from "@/tailadmin/icons"
import { cn } from "@/tailadmin/utils/cn"

/** One choice of a few, with how many each holds when that is known. */
export function Segmented({ label, options, value, onChange }: { label: string; options: { value: string; label: string; count?: number }[]; value: string; onChange: (value: string) => void }) {
  return (
    <div role="group" aria-label={label} className="flex max-w-full flex-wrap gap-1 rounded-xl border border-line bg-panel p-1">
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={value === o.value} onClick={() => onChange(o.value)}
          className={cn("flex items-center gap-2 rounded-lg px-3 py-1.5 text-sm font-medium whitespace-nowrap", value === o.value ? "bg-brand-500 text-white" : "text-soft hover:text-ink")}>
          {o.label}
          {o.count !== undefined && <span className={cn("rounded-full px-1.5 text-xs tabular-nums", value === o.value ? "bg-white/20" : "bg-raised")}>{o.count}</span>}
        </button>
      ))}
    </div>
  )
}

export const FIELD = "h-10 w-full rounded-lg border border-line bg-panel px-3 text-sm text-ink placeholder:text-soft focus:border-brand-500 focus:ring-3 focus:ring-brand-500/20 focus:outline-hidden"

export const Label = ({ htmlFor, children }: { htmlFor: string; children: ReactNode }) => <label htmlFor={htmlFor} className="mb-1.5 block text-xs font-medium text-soft">{children}</label>

export function Select({ className, children, ...props }: ComponentProps<"select">) {
  return (
    <span className="relative block">
      <select {...props} className={cn(FIELD, "appearance-none bg-none pe-9", className)}>{children}</select>
      <ChevronDownIcon aria-hidden className="pointer-events-none absolute top-3 right-3 size-4 text-soft" />
    </span>
  )
}

const NOTICE = { good: "border-ok/30 bg-ok/10 text-ok", bad: "border-bad/30 bg-bad/10 text-bad", plain: "border-line bg-raised text-soft" }

export const Notice = ({ tone = "plain", role, children }: { tone?: keyof typeof NOTICE; role?: "status" | "alert"; children: ReactNode }) => (
  <div role={role} className={cn("rounded-xl border px-4 py-3 text-sm", NOTICE[tone])}>{children}</div>
)

/** Labelled values, one under the other. */
export const Facts = ({ items }: { items: [string, ReactNode][] }) => (
  <dl className="divide-y divide-line text-sm">
    {items.map(([label, value]) => (
      <div key={label} className="grid grid-cols-[minmax(6rem,35%)_1fr] gap-3 py-2 first:pt-0 last:pb-0">
        <dt className="text-soft">{label}</dt>
        <dd className="min-w-0 wrap-anywhere whitespace-pre-wrap text-ink">{value}</dd>
      </div>
    ))}
  </dl>
)
