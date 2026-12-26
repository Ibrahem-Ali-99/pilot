import { humanize } from "@/explain"
import { ChevronDownIcon } from "@/tailadmin/icons"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/tailadmin/ui/collapsible"
import { Text } from "@/ui"

/** Stored values as they are, nested ones indented. */
export function Fields({ value }: { value: unknown }) {
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="text-gray-500">none</span>
    return <ul className="flex flex-col gap-2">{value.map((item, i) => <li key={i}><Fields value={item} /></li>)}</ul>
  }
  if (value && typeof value === "object")
    return (
      <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[minmax(8rem,max-content)_1fr]">
        {Object.entries(value).map(([key, item]) => (
          <div key={key} className="contents">
            <dt className="text-gray-500">{humanize(key)}</dt>
            <dd className="min-w-0 break-all whitespace-pre-wrap"><Fields value={item} /></dd>
          </div>
        ))}
      </dl>
    )
  return <Text>{value}</Text>
}

export function Technical({ children }: { children: React.ReactNode }) {
  return (
    <Collapsible>
      <CollapsibleTrigger className="group mt-1 inline-flex items-center gap-1 rounded text-xs font-medium text-gray-500 hover:text-brand-500 dark:text-gray-400">
        <ChevronDownIcon className="size-4 group-data-panel-open:rotate-180" />
        Technical details
      </CollapsibleTrigger>
      <CollapsibleContent>
        <div className="mt-2 rounded-lg bg-gray-50 p-3 text-xs text-gray-700 dark:bg-white/5 dark:text-gray-300">{children}</div>
      </CollapsibleContent>
    </Collapsible>
  )
}
