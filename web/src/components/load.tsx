import type { ReactNode } from "react"

import type { ApiError } from "@/api"
import { Button } from "@/tailadmin/ui/button"
import { Skeleton } from "@/tailadmin/ui/skeleton"

/** Loading, error and ready states of one request. */
export function Loaded<T>({ state, children }: { state: { data?: T; error?: ApiError; reload: () => void }; children: (data: T) => ReactNode }) {
  if (state.error)
    return (
      <div role="alert" className="flex flex-wrap items-center gap-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700 dark:border-red-500/30 dark:bg-red-500/15 dark:text-red-400">
        <p>{state.error.message}</p>
        <Button variant="outline" size="sm" onClick={state.reload}>Try again</Button>
      </div>
    )
  if (state.data === undefined)
    return (
      <div className="flex flex-col gap-3" role="status" aria-label="Loading">
        <Skeleton className="h-8 w-48" />
        <Skeleton className="h-32 w-full" />
      </div>
    )
  return <>{children(state.data)}</>
}

export const Nothing = ({ children }: { children: ReactNode }) => (
  <p className="rounded-xl border border-dashed border-gray-200 p-8 text-center text-sm text-gray-500 dark:border-gray-800 dark:text-gray-400">{children}</p>
)
