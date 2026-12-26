import { stateLabel, type Tone } from "@/explain"
import { cn } from "@/tailadmin/utils/cn"

// Green is proven, amber a deliberate stop, red a real failure; the accent marks what is waiting for a person.
const LOOK: Record<Tone, string> = {
  good: "border-ok/30 bg-ok/10 text-ok",
  stop: "border-warn/30 bg-warn/10 text-warn",
  fail: "border-bad/30 bg-bad/10 text-bad",
  wait: "border-brand-500/40 bg-brand-500/15 text-accent-ink",
  plain: "border-line bg-raised text-soft",
}

export function StateBadge({ state, category, className }: { state: string; category?: string | null; className?: string }) {
  const [label, tone] = stateLabel(state, category)
  return (
    <span className={cn("inline-flex w-fit items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap", LOOK[tone], className)}>
      <svg aria-hidden width="6" height="6"><circle cx="3" cy="3" r="3" fill="currentColor" /></svg>
      {label}
    </span>
  )
}
