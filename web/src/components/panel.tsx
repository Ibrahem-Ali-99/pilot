import type { ReactNode } from "react"

import { Card } from "@/tailadmin/ui/card"
import { cn } from "@/tailadmin/utils/cn"

interface Props { title: string; note?: ReactNode; action?: ReactNode; className?: string; children: ReactNode }

/** A titled TailAdmin card. */
export function Panel({ title, note, action, className, children }: Props) {
  return (
    <Card className={cn("min-w-0 gap-4 p-5 sm:p-5", className)}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-base font-semibold text-ink">{title}</h2>
          {note && <p className="mt-0.5 text-sm text-soft">{note}</p>}
        </div>
        {action}
      </div>
      {children}
    </Card>
  )
}
