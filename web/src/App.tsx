import { useCallback, useEffect, useState } from "react"

import { api, onSessionExpired, token } from "@/api"
import { AppHeader } from "@/layout/AppHeader"
import { AppSidebar, type NavPage } from "@/layout/AppSidebar"
import { Approvals } from "@/pages/Approvals"
import { Catalog } from "@/pages/Catalog"
import { NewRun } from "@/pages/NewRun"
import { Exceptions } from "@/pages/Exceptions"
import { Overview } from "@/pages/Overview"
import { RunDetail } from "@/pages/RunDetail"
import { Runs } from "@/pages/Runs"
import { SignIn } from "@/pages/SignIn"
import { AlertIcon, CheckCircleIcon, LayerIcon, LayoutGridIcon, ListIcon, PlayIcon } from "@/tailadmin/icons"
import { SidebarInset, SidebarProvider } from "@/tailadmin/ui/sidebar"
import { Skeleton } from "@/tailadmin/ui/skeleton"
import { TooltipProvider } from "@/tailadmin/ui/tooltip"
import type { Approval, Exception, Me, Page } from "@/types"

const PAGES: NavPage[] = [
  { path: "overview", label: "Overview", group: "Operate", icon: <LayoutGridIcon />, needs: ["execution.read"] },
  { path: "runs", label: "Runs", group: "Operate", icon: <ListIcon />, needs: ["execution.read"] },
  { path: "approvals", label: "Approvals", group: "Operate", icon: <CheckCircleIcon />, needs: ["approval.read"] },
  { path: "exceptions", label: "Exceptions", group: "Operate", icon: <AlertIcon />, needs: ["exception.read"] },
  { path: "workflows", label: "Workflows", group: "Configure", icon: <LayerIcon />, needs: ["workflow.read", "connection.read"] },
  { path: "new-run", label: "New run", group: "Configure", icon: <PlayIcon />, needs: ["execution.submit"] },
]

/** How much is waiting for a person, shown beside the menu entries. Read again on every page change. */
function useCounts(me: Me | null, page: string) {
  const [counts, setCounts] = useState<Record<string, number>>({})
  useEffect(() => {
    if (!me) return
    let live = true
    const total = (path: string, permission: string) =>
      me.permissions.includes(permission) ? api<Page<Approval | Exception>>(path).then((p) => p.total, () => 0) : Promise.resolve(0)
    void Promise.all([
      total("/v1/inbox/approvals?status=PENDING&limit=1", "approval.read"),
      total("/v1/inbox/exceptions?status=OPEN&limit=1", "exception.read"),
    ]).then(([approvals, exceptions]) => live && setCounts({ approvals, exceptions }))
    return () => {
      live = false
    }
  }, [me, page])
  return counts
}

const useRoute = () => {
  const read = () => window.location.hash.replace(/^#\//, "").split("/")
  const [route, setRoute] = useState(read)
  useEffect(() => {
    const change = () => setRoute(read())
    window.addEventListener("hashchange", change)
    return () => window.removeEventListener("hashchange", change)
  }, [])
  return route
}

export function App() {
  const [me, setMe] = useState<Me | null>(null)
  const [checking, setChecking] = useState(() => token.get() !== null)
  const [notice, setNotice] = useState("")
  const [page = "", id] = useRoute()
  const counts = useCounts(me, `${page}/${id ?? ""}`)

  const load = useCallback(() => api<Me>("/v1/auth/me").then(setMe, () => token.clear()).finally(() => setChecking(false)), [])
  useEffect(() => {
    onSessionExpired(() => {
      setMe(null)
      setNotice("Your session ended. Sign in again.")
    })
    if (token.get()) void load()
  }, [load])

  if (checking) return <Skeleton className="m-6 h-32" role="status" aria-label="Loading" />
  if (!me) return <SignIn notice={notice} onSignedIn={load} />

  const can = (permission: string) => me.permissions.includes(permission)
  const allowed = PAGES.filter((p) => p.needs.some(can))
  const current = allowed.find((p) => p.path === page) ?? (page === "" ? allowed[0] : undefined)
  const signOut = async () => {
    await api("/v1/auth/logout", { method: "POST" }).catch(() => undefined)
    token.clear()
    setNotice("")
    setMe(null)
    window.location.hash = ""
  }

  return (
    <TooltipProvider>
      <a
        href="#content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-brand-500 focus:px-3 focus:py-2 focus:text-white"
        onClick={(e) => { e.preventDefault(); document.getElementById("content")?.focus() }}
      >
        Skip to content
      </a>
      <SidebarProvider>
        <AppSidebar pages={allowed} current={current?.path} counts={counts} user={{ name: me.display_name, roles: me.roles.join(", ") }} onSignOut={signOut} />
        <SidebarInset id="content" tabIndex={-1} className="min-w-0 bg-page">
          <AppHeader title={current?.label ?? "PILOT"} user={{ name: me.display_name, roles: me.roles.join(", ") }} canSearch={can("execution.read")} onSignOut={signOut} />
          {/* A limit on the width: on a large screen the page stays readable instead of stretching. */}
          <div key={`${current?.path}/${id ?? ""}`} className="mx-auto flex w-full max-w-[110rem] flex-col gap-4 p-4 md:gap-6 md:p-6">
            {!current && <p role="alert">Your role does not include this page.</p>}
            {current?.path === "overview" && <Overview can={can} />}
            {current?.path === "runs" && (id ? <RunDetail id={id} can={can} /> : <Runs />)}
            {current?.path === "approvals" && <Approvals can={can} selected={id} />}
            {current?.path === "exceptions" && <Exceptions can={can} selected={id} />}
            {current?.path === "workflows" && <Catalog can={can} />}
            {current?.path === "new-run" && <NewRun />}
          </div>
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  )
}
