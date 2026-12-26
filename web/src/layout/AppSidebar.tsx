import { initials } from "@/lib/people"
import { LogOutIcon, SendIcon } from "@/tailadmin/icons"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/tailadmin/ui/dropdown"
import {
  Sidebar, SidebarContent, SidebarFooter, SidebarGroup, SidebarGroupLabel, SidebarHeader, SidebarMenu, SidebarMenuItem,
} from "@/tailadmin/ui/sidebar"
import { cn } from "@/tailadmin/utils/cn"
import { Text } from "@/ui"

export interface NavPage { path: string; label: string; group: string; icon: React.ReactNode; needs: string[] }

interface Props {
  pages: NavPage[]
  current?: string
  counts: Record<string, number>
  user: { name: string; roles: string }
  onSignOut: () => void
}

export const Logo = ({ className }: { className?: string }) => (
  <span className={cn("flex items-center gap-2.5 text-white", className)}>
    <span className="flex size-9 items-center justify-center rounded-lg bg-brand-500">
      <SendIcon className="size-5" />
    </span>
    <span className="text-xl font-semibold tracking-wide">PILOT</span>
  </span>
)

export function AppSidebar({ pages, current, counts, user, onSignOut }: Props) {
  const groups = [...new Set(pages.map((p) => p.group))]
  return (
    <Sidebar>
      <SidebarHeader className="px-5 pt-6 pb-6">
        <a href="#/" className="w-fit"><Logo /></a>
      </SidebarHeader>
      <SidebarContent className="overflow-y-auto px-4">
        <nav aria-label="Main" className="flex flex-col gap-6">
          {groups.map((group) => (
            <SidebarGroup key={group} className="p-0">
              <SidebarGroupLabel className="mb-2 h-auto px-3 text-xs leading-5 text-gray-400">{group}</SidebarGroupLabel>
              <SidebarMenu className="gap-1">
                {pages.filter((p) => p.group === group).map((page) => {
                  const active = current === page.path
                  return (
                    <SidebarMenuItem key={page.path}>
                      <a
                        href={`#/${page.path}`}
                        aria-current={active ? "page" : undefined}
                        className={cn("menu-item [&_svg]:size-5", active ? "bg-brand-500 text-white" : "text-gray-300 hover:bg-white/5 hover:text-white")}
                      >
                        {page.icon}
                        <span className="flex-1">{page.label}</span>
                        {!!counts[page.path] && (
                          <span className={cn("rounded-full px-2 py-0.5 text-xs tabular-nums", active ? "bg-white/20 text-white" : "bg-white/10 text-gray-200")}>
                            {counts[page.path]}
                          </span>
                        )}
                      </a>
                    </SidebarMenuItem>
                  )
                })}
              </SidebarMenu>
            </SidebarGroup>
          ))}
        </nav>
      </SidebarContent>
      <SidebarFooter className="border-t border-white/10 p-4">
        <DropdownMenu>
          <DropdownMenuTrigger className="flex w-full items-center gap-3 rounded-lg p-2 text-left hover:bg-white/5">
            <span aria-hidden className="flex size-10 shrink-0 items-center justify-center rounded-full bg-white/10 text-sm font-medium text-white uppercase">
              {initials(user.name)}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium text-white"><Text>{user.name}</Text></span>
              <span className="block truncate text-xs text-gray-400 capitalize">{user.roles}</span>
            </span>
          </DropdownMenuTrigger>
          <DropdownMenuContent side="top" align="start" className="w-60 p-2">
            <DropdownMenuItem onClick={onSignOut}>
              <LogOutIcon className="size-5" />
              Sign out
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarFooter>
    </Sidebar>
  )
}
