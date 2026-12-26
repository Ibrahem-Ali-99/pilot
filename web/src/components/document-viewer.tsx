import { DownloadIcon, FileTextIcon, ImageIcon } from "lucide-react"
import { useCallback, useState } from "react"

import { apiBytes, type ApiError } from "@/api"
import { Loaded } from "@/components/load"
import { humanize } from "@/explain"
import { cn } from "@/tailadmin/utils/cn"
import { useLoad } from "@/ui"

export interface Doc { doc_type: string; sha256: string; size: number; content_type: string }

const EXTENSIONS: Record<string, string> = { "application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg" }
export const format = (contentType: string) => EXTENSIONS[contentType]?.toUpperCase() ?? "File"

interface Line { x: number; y: number; size: number; bold: boolean; grey: number; text: string }

/** The lines of an uncompressed one-page PDF, where the file says to draw them. Anything else is left to a download. */
function pdfLines(source: string): Line[] {
  const found = source.matchAll(/BT \/F(\d) (\d+) Tf ([\d.]+) g (\d+) (\d+) Td \(((?:\\.|[^\\)])*)\) Tj ET/g)
  return [...found].map((m) => ({ bold: m[1] === "2", size: Number(m[2]), grey: Number(m[3]), x: Number(m[4]), y: 842 - Number(m[5]), text: m[6]!.replace(/\\(.)/g, "$1") }))
}

/** Images are shown as data addresses, which the security policy allows; nothing is handed to a plug-in or frame. */
function dataUrl(data: ArrayBuffer, type: string) {
  const bytes = new Uint8Array(data)
  let binary = ""
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return `data:${type};base64,${btoa(binary)}`
}

function Page({ path, doc }: { path: string; doc: Doc }) {
  const load = useCallback(() => apiBytes(path), [path])
  const state = useLoad(load)
  const name = humanize(doc.doc_type)
  return (
    <Loaded state={state}>
      {(data) => {
        if (doc.content_type.startsWith("image/")) return <img src={dataUrl(data, doc.content_type)} alt={name} className="w-full rounded-lg border border-line" />
        const source = new TextDecoder("latin1").decode(data)
        const lines = doc.content_type === "application/pdf" ? pdfLines(source) : []
        if (lines.length === 0)
          return <pre className="max-h-96 overflow-auto rounded-lg bg-raised p-3 text-xs whitespace-pre-wrap text-ink" tabIndex={0}>{(source.match(/[\x20-\x7e]{6,}/g) ?? []).join("\n") || "No readable text. Download the file to look at it."}</pre>
        return (
          <svg viewBox="0 0 595 842" role="document" aria-label={name} className="w-full rounded-lg border border-line bg-white">
            <rect width="595" height="30" fill="#29386e" />
            {lines.map((l, i) => (
              <text key={i} x={l.x} y={l.y} fontSize={l.size} fontWeight={l.bold ? 700 : 400} fill={`rgb(${Array(3).fill(Math.round(l.grey * 255)).join(",")})`} fontFamily="Arial, Helvetica, sans-serif">{l.text}</text>
            ))}
          </svg>
        )
      }}
    </Loaded>
  )
}

/** The files an approval is bound to, one shown at a time. */
export function DocumentViewer({ approvalId, documents }: { approvalId: string; documents: Doc[] }) {
  const [chosen, setChosen] = useState(0)
  const [problem, setProblem] = useState("")
  const doc = documents[Math.min(chosen, documents.length - 1)]
  if (!doc) return null
  const path = (d: Doc) => `/v1/approvals/${encodeURIComponent(approvalId)}/documents/${encodeURIComponent(d.sha256)}`
  const save = async () => {
    setProblem("")
    try {
      const data = await apiBytes(path(doc))
      const link = document.createElement("a")
      link.href = URL.createObjectURL(new Blob([data], { type: "application/octet-stream" }))
      link.download = `${doc.doc_type}-${doc.sha256.slice(0, 12)}.${EXTENSIONS[doc.content_type] ?? "bin"}`
      link.click()
      URL.revokeObjectURL(link.href)
    } catch (e) {
      setProblem((e as ApiError).message)
    }
  }
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div role="group" aria-label="Documents" className="flex flex-wrap gap-1.5">
        {documents.map((d, i) => {
          const Icon = d.content_type.startsWith("image/") ? ImageIcon : FileTextIcon
          return (
            <button key={d.sha256 + d.doc_type} type="button" aria-pressed={d === doc} onClick={() => setChosen(i)}
              className={cn("flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium", d === doc ? "border-brand-500 bg-brand-500/15 text-ink" : "border-line text-soft hover:text-ink")}>
              <Icon aria-hidden className="size-3.5" />
              {humanize(d.doc_type)}
            </button>
          )
        })}
      </div>
      <div className="flex items-center justify-between gap-2 text-xs text-soft">
        <span className="truncate">{format(doc.content_type)}, {Math.max(1, Math.round(doc.size / 1024))} KB, fingerprint {doc.sha256.slice(0, 10)}</span>
        <button type="button" onClick={save} className="flex shrink-0 items-center gap-1 rounded font-medium text-accent-ink hover:underline">
          <DownloadIcon aria-hidden className="size-3.5" />Download
        </button>
      </div>
      {problem && <p role="alert" className="text-sm text-bad">{problem}</p>}
      <Page key={doc.sha256} path={path(doc)} doc={doc} />
    </div>
  )
}
