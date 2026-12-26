import { CheckIcon, FileTextIcon, MinusIcon, XIcon } from "lucide-react"

import { DocumentViewer } from "@/components/document-viewer"
import { Nothing } from "@/components/load"
import { Panel } from "@/components/panel"
import type { Comparison, DocumentCheck, Match } from "@/lib/record"
import { Text } from "@/ui"

const MARK: Record<Match, { Icon: typeof CheckIcon; color: string; label: string }> = {
  match: { Icon: CheckIcon, color: "text-ok", label: "Matches" },
  differs: { Icon: XIcon, color: "text-bad", label: "Differs" },
  unwritten: { Icon: MinusIcon, color: "text-soft", label: "Not written" },
}

const TYPES: Record<string, string> = { PDF: "application/pdf", PNG: "image/png", JPEG: "image/jpeg" }

/** An email address may break after its @ and before its ending, not in the middle of a word. */
export const Value = ({ children }: { children: string | null }) => {
  const [name, domain] = (children ?? "").split("@")
  if (!domain) return <Text>{children}</Text>
  const dot = domain.lastIndexOf(".")
  return <><Text>{`${name}@`}</Text><wbr /><Text>{domain.slice(0, dot)}</Text><wbr /><Text>{domain.slice(dot)}</Text></>
}

function MatchMark({ match }: { match: Match }) {
  const { Icon, color, label } = MARK[match]
  return (
    <span className={`flex justify-center ${color}`} title={label}>
      <Icon aria-hidden className="size-4" />
      <span className="sr-only">{label}</span>
    </span>
  )
}

export function RecordPanel({ comparison }: { comparison: Comparison | null }) {
  if (!comparison) return <Panel title="Record"><Nothing>No record was read.</Nothing></Panel>
  const { rows, sourceName, targetName } = comparison
  const count = (match: Match) => rows.filter((r) => r.match === match).length
  const summary = count("unwritten") === rows.length ? "Nothing was written to the target."
    : [`${count("match")} of ${rows.length} values match`, count("differs") && `${count("differs")} differ`, count("unwritten") && `${count("unwritten")} not written`].filter(Boolean).join(", ") + "."
  return (
    <Panel title="Source and target" note={summary}>
      <table className="w-full table-fixed text-sm">
        <thead>
          <tr className="border-b border-line text-left text-xs text-soft">
            <th className="w-[20%] py-2 pe-2 font-medium">Field</th>
            <th className="py-2 pe-2 font-medium">{sourceName}</th>
            <th className="py-2 pe-2 font-medium">{targetName}</th>
            <th className="w-8 py-2"><span className="sr-only">Match</span></th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.map((r) => (
            <tr key={r.label} className="align-top">
              <th scope="row" className="py-2 pe-2 text-left font-normal wrap-anywhere text-soft">{r.label}</th>
              <td className="py-2 pe-2 wrap-anywhere text-ink"><Value>{r.source}</Value></td>
              <td className="py-2 pe-2 wrap-anywhere text-ink"><Value>{r.target}</Value></td>
              <td className="py-2"><MatchMark match={r.match} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  )
}

/** `approvalId` is given only to people who may open the files of that request. */
export function DocumentsPanel({ documents, approvalId }: { documents: DocumentCheck[]; approvalId?: string }) {
  return (
    <Panel title="Documents" note={`${documents.filter((d) => d.match === "match").length} of ${documents.length} held by the portal with the same fingerprint.`}>
      <ul className="flex flex-col divide-y divide-line">
        {documents.map((d) => (
          <li key={d.sha256} className="flex items-center gap-3 py-2.5 first:pt-0 last:pb-0">
            <FileTextIcon aria-hidden className="size-5 shrink-0 text-accent-ink" />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium text-ink">{d.type}</span>
              <span className="block truncate text-xs text-soft">{d.format}, {d.size} bytes, fingerprint {d.sha256.slice(0, 10)}</span>
            </span>
            <MatchMark match={d.match} />
          </li>
        ))}
      </ul>
      {approvalId && <DocumentViewer approvalId={approvalId} documents={documents.map((d) => ({ doc_type: d.type.toLowerCase().replace(/ /g, "_"), sha256: d.sha256, size: d.size, content_type: TYPES[d.format] ?? "" }))} />}
    </Panel>
  )
}
