import { useCallback, useEffect, useState } from "react"
import type { ApiError } from "./api"

export function useLoad<T>(load: () => Promise<T>) {
  const [state, setState] = useState<{ data?: T; error?: ApiError; loading: boolean }>({ loading: true })
  const [round, setRound] = useState(0)
  useEffect(() => {
    let live = true
    load().then(
      (data) => live && setState({ data, loading: false }),
      (error: ApiError) => live && setState((s) => ({ data: s.data, error, loading: false })),
    )
    return () => {
      live = false
    }
  }, [load, round])
  const reload = useCallback(() => setRound((n) => n + 1), [])
  return { ...state, reload }
}

const show = (value: unknown) => (value === null || value === undefined || value === "" ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value))

/** Business text: isolated so that right-to-left or control characters cannot reorder the text around it. Always escaped by React. */
export const Text = ({ children }: { children: unknown }) => <bdi>{show(children)}</bdi>
