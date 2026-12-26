import { Building2Icon, PackageIcon, UserPlusIcon, WorkflowIcon as OtherIcon } from "lucide-react"

import { cn } from "@/tailadmin/utils/cn"

const ICONS: Record<string, typeof OtherIcon> = { register_customer: UserPlusIcon, register_supplier: Building2Icon, sync_fulfillment: PackageIcon }

export function WorkflowIcon({ id, className }: { id: string; className?: string }) {
  const Icon = ICONS[id] ?? OtherIcon
  return (
    <span aria-hidden className={cn("flex size-9 shrink-0 items-center justify-center rounded-lg border border-line bg-raised text-accent-ink", className)}>
      <Icon className="size-4" />
    </span>
  )
}
