import { LogOutIcon, SearchIcon } from "lucide-react"
import { useEffect, useState, type FormEvent } from "react"

import { initials } from "@/lib/people"
import { api, type ApiError } from "@/api"
import { MenuTwoIcon, MoonIcon, SunIcon } from "@/tailadmin/icons"
import { useTheme } from "@/tailadmin/theme-context"
import { Button } from "@/tailadmin/ui/button"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/tailadmin/ui/dropdown"
import { useSidebar } from "@/tailadmin/ui/sidebar"
import { cn } from "@/tailadmin/utils/cn"
import type { Page, Run } from "@/types"
import { Text } from "@/ui"

type Health = "checking" | "ok" | "worker" | "down"
const HEALTH: Record<Health, [string, string]> = {
  checking: ["Checking status", "text-soft"],
  ok: ["All systems running", "text-ok"],
  worker: ["No worker is running", "text-warn"],
  down: ["PILOT is not answering", "text-bad"],
}

/** The API and its database answer /ready; a worker is alive when it reported in the last seconds. */
function useHealth() {
  const [health, setHealth] = useState<Health>("checking")
  useEffect(() => {
    let live = true
    const check = async () => {
      try {
        await api("/ready")
        const workers = await api<{ alive: boolean; status: string }[]>("/v1/workers")
        if (live) setHealth(workers.some((w) => w.alive && w.status === "ACTIVE") ? "ok" : "worker")
      } catch {
        if (live) setHealth("down")
      }
    }
    void check()
    const timer = window.setInterval(check, 10_000)
    return () => {
      live = false
      window.clearInterval(timer)
    }
  }, [])
  return health
}

function Search() {
  const [problem, setProblem] = useState("")
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const form = event.currentTarget
    const key = String(new FormData(form).get("record") ?? "").trim().toUpperCase()
    if (!key) return
    setProblem("")
    try {
      const page = await api<Page<Run>>(`/v1/history?limit=1&business_key=${encodeURIComponent(key)}`)
      const run = page.items[0]
      if (!run) return setProblem(`No run for ${key}.`)
      form.reset()
      window.location.hash = `#/runs/${run.id}`
    } catch (e) {
      setProblem((e as ApiError).message)
    }
  }
  return (
    <form role="search" onSubmit={submit} className="relative hidden w-full max-w-sm md:block">
      <SearchIcon aria-hidden className="pointer-events-none absolute start-3 top-2.5 size-4 text-soft" />
      <input
        name="record"
        aria-label="Search by record number"
        placeholder="Search a record number, then press Enter"
        autoComplete="off"
        onChange={() => setProblem("")}
        className="h-9 w-full rounded-lg border border-line bg-raised ps-9 pe-3 text-sm text-ink placeholder:text-soft focus:border-brand-500 focus:ring-1 focus:ring-brand-500"
      />
      {problem && <p role="status" className="absolute top-11 z-10 rounded-lg border border-line bg-raised px-3 py-1.5 text-sm text-ink"><Text>{problem}</Text></p>}
    </form>
  )
}

interface Props { title: string; user: { name: string; roles: string }; canSearch: boolean; onSignOut: () => void }

export function AppHeader({ title, user, canSearch, onSignOut }: Props) {
  const { toggleSidebar } = useSidebar()
  const { theme, toggleTheme } = useTheme()
  const [label, color] = HEALTH[useHealth()]
  return (
    <header className="sticky top-0 z-40 flex h-16 w-full items-center gap-3 border-b border-line bg-panel px-4 md:px-6">
      <Button variant="outline" size="icon" className="text-soft" onClick={toggleSidebar} aria-label="Toggle Sidebar">
        <MenuTwoIcon className="size-auto!" />
      </Button>
      <h1 className="text-title-sm font-semibold text-ink">{title}</h1>
      <div className="flex flex-1 justify-center">{canSearch && <Search />}</div>
      <span role="status" className={cn("flex items-center gap-2 text-sm font-medium", color)}>
        <svg aria-hidden width="8" height="8"><circle cx="4" cy="4" r="4" fill="currentColor" /></svg>
        <span className="sr-only lg:not-sr-only">{label}</span>
      </span>
      <Button variant="outline" size="icon" onClick={toggleTheme} aria-label={theme === "dark" ? "Use the light theme" : "Use the dark theme"}>
        {theme === "dark" ? <SunIcon /> : <MoonIcon />}
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger aria-label="Your account" className="flex size-9 shrink-0 items-center justify-center rounded-full bg-brand-500 text-sm font-medium text-white uppercase">
          {initials(user.name)}
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-60 p-2">
          <div className="border-b border-line px-3 py-2">
            <p className="text-sm font-medium text-ink"><Text>{user.name}</Text></p>
            <p className="text-xs text-soft capitalize">{user.roles}</p>
          </div>
          <DropdownMenuItem onClick={onSignOut}>
            <LogOutIcon className="size-4" />
            Sign out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </header>
  )
}
