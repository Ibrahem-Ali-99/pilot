import { CheckIcon, ClockIcon, MinusIcon, SquareIcon, XIcon } from "lucide-react"

import type { Progress, Stage } from "@/lib/stages"
import { cn } from "@/tailadmin/utils/cn"

const LOOK: Record<Progress, { Icon: typeof CheckIcon; dot: string; text: string }> = {
  done: { Icon: CheckIcon, dot: "border-ok bg-ok/15 text-ok", text: "Done" },
  waiting: { Icon: ClockIcon, dot: "border-brand-500 bg-brand-500/15 text-accent-ink", text: "Waiting" },
  stopped: { Icon: SquareIcon, dot: "border-warn bg-warn/15 text-warn", text: "Stopped here" },
  failed: { Icon: XIcon, dot: "border-bad bg-bad/15 text-bad", text: "Failed" },
  unneeded: { Icon: MinusIcon, dot: "border-line bg-raised text-soft", text: "Not needed" },
  unreached: { Icon: MinusIcon, dot: "border-dashed border-line text-soft", text: "Not reached" },
}

export function StageProgress({ stages }: { stages: { stage: Stage; state: Progress; note?: string }[] }) {
  return (
    <ol aria-label="Progress" className="grid grid-cols-5">
      {stages.map(({ stage, state, note }, i) => {
        const { Icon, dot, text } = LOOK[state]
        return (
          <li key={stage} className="relative flex min-w-0 flex-col items-center gap-2 text-center">
            {i > 0 && <span aria-hidden className={cn("absolute top-5 right-[calc(50%+1.75rem)] left-[calc(-50%+1.75rem)] h-0.5", state === "done" ? "bg-ok" : "bg-line")} />}
            <span aria-hidden className={cn("flex size-10 items-center justify-center rounded-full border-2", dot)}><Icon className="size-4" /></span>
            <span className="min-w-0">
              <span className="block text-sm font-semibold text-ink">{stage}</span>
              <span className="block text-xs text-soft">{note ?? text}</span>
            </span>
          </li>
        )
      })}
    </ol>
  )
}
