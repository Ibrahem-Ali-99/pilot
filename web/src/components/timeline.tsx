import { CheckIcon, ClockIcon, PencilIcon, SquareIcon, UserCheckIcon, XIcon } from "lucide-react"

import { cn } from "@/tailadmin/utils/cn"

export type Mark = "done" | "write" | "person" | "wait" | "stop" | "fail" | "plain"

const Dot = ({ className }: { className?: string }) => <svg className={className} viewBox="0 0 8 8"><circle cx="4" cy="4" r="3" fill="currentColor" /></svg>

const LOOK: Record<Mark, { Icon: React.ComponentType<{ className?: string }>; dot: string }> = {
  done: { Icon: CheckIcon, dot: "border-ok/40 bg-ok/10 text-ok" },
  write: { Icon: PencilIcon, dot: "border-brand-500 bg-brand-500 text-white" },
  person: { Icon: UserCheckIcon, dot: "border-brand-500 bg-brand-500/20 text-accent-ink" },
  wait: { Icon: ClockIcon, dot: "border-dashed border-brand-500 text-accent-ink" },
  stop: { Icon: SquareIcon, dot: "border-warn/50 bg-warn/10 text-warn" },
  fail: { Icon: XIcon, dot: "border-bad/50 bg-bad/10 text-bad" },
  plain: { Icon: Dot, dot: "border-line bg-raised text-soft" },
}

export interface Entry { key: string; mark: Mark; title: React.ReactNode; detail?: React.ReactNode; time?: string; more?: React.ReactNode }

export function Timeline({ entries }: { entries: Entry[] }) {
  return (
    <ol>
      {entries.map((entry, i) => {
        const { Icon, dot } = LOOK[entry.mark]
        return (
          <li key={entry.key} className="relative flex gap-3 pb-4 last:pb-0">
            {i < entries.length - 1 && <span aria-hidden className="absolute top-8 bottom-0 left-3.5 w-px bg-line" />}
            <span aria-hidden className={cn("flex size-7 shrink-0 items-center justify-center rounded-full border", dot)}>
              <Icon className="size-3.5" />
            </span>
            <div className="min-w-0 flex-1 pt-0.5">
              <div className="flex items-start gap-3">
                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
                  <span className="text-sm font-medium text-ink">{entry.title}</span>
                  {entry.mark === "write" && <span className="rounded-full border border-brand-500/40 bg-brand-500/15 px-2 text-xs font-medium text-accent-ink">Change made</span>}
                </div>
                {entry.time && <span className="shrink-0 text-xs text-soft tabular-nums">{entry.time}</span>}
              </div>
              {entry.detail && <div className="mt-0.5 text-sm text-soft">{entry.detail}</div>}
              {entry.more}
            </div>
          </li>
        )
      })}
    </ol>
  )
}
