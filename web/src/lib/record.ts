import { humanize } from "@/explain"
import type { Approval, Step } from "@/types"

type Values = Record<string, unknown>
const object = (value: unknown): Values => (value && typeof value === "object" && !Array.isArray(value) ? (value as Values) : {})
const output = (steps: Step[], id: string) => object(steps.find((s) => s.step_id === id)?.output)
/** The page the target showed after the last write: its values are what the target holds. */
const written = (steps: Step[], ids: string[]) => ids.reduce<Values>((held, id) => ({ ...held, ...object(object(output(steps, id).submit).record) }), {})

export type Match = "match" | "differs" | "unwritten"
export interface Row { label: string; source: string; target: string | null; match: Match }
export interface Comparison { sourceName: string; targetName: string; rows: Row[] }

const text = (value: unknown) => (value === null || value === undefined || value === "" ? null : String(value))

function row(label: string, source: unknown, target: unknown, differs = false): Row {
  const wanted = text(source) ?? "—"
  const held = text(target)
  return { label, source: wanted, target: held, match: differs ? "differs" : held === null ? "unwritten" : held === wanted ? "match" : "differs" }
}

const CUSTOMER: [string, string, string][] = [
  ["source_id", "Number", "External source identifier"], ["name", "Name", "Full name"], ["company", "Company", "Company name"], ["email", "Email", "Email"],
  ["phone", "Phone", "Phone"], ["address", "Address", "Address"], ["category", "Category", "Customer category"],
]
const SUPPLIER: [string, string, string][] = [
  ["legal_name", "Legal name", "Legal name"], ["trading_name", "Trading name", "Trading name"], ["tax_id", "Tax number", "Tax number"], ["country", "Country", "Country"],
  ["contact_name", "Contact", "Contact person"], ["email", "Email", "Contact email"], ["phone", "Phone", "Phone"], ["address", "Address", "Business address"],
]

/** Source values beside the values recorded in the target. Only what the run itself recorded is shown. */
export function compare(workflow: string, steps: Step[]): Comparison | null {
  if (workflow === "register_customer" || workflow === "register_supplier") {
    const customer = workflow === "register_customer"
    const source = object(customer ? output(steps, "fetch_customer").customer : output(steps, "fetch_supplier").supplier)
    if (Object.keys(source).length === 0) return null
    const held = written(steps, customer ? ["register"] : ["create_profile", "save_contact", "finalize"])
    // Fields the portal search itself reported as different (an existing record that disagrees).
    const found = object(customer ? output(steps, "lookup_existing").existing : output(steps, "lookup_portal").portal)
    const differing = Array.isArray(found.diff) ? (found.diff as string[]) : []
    return {
      sourceName: customer ? "CRM" : "Procurement",
      targetName: customer ? "Customer portal" : "Supplier portal",
      rows: (customer ? CUSTOMER : SUPPLIER).map(([key, label, there]) => row(label, source[key], held[there], differing.includes(key))),
    }
  }
  if (workflow === "sync_fulfillment") {
    const quantities = object(output(steps, "compare").quantities)
    const shipment = object(object(output(steps, "lookup_shipment").shipment).record)
    if (!quantities.lines) return null
    const after = output(steps, "oms_readback")
    const ack = object(object(output(steps, "ack_readback").shipment).record)
    const lines = quantities.lines as { sku: string; ordered: number; fulfilled: number }[]
    return {
      sourceName: "Order and warehouse",
      targetName: "Order system",
      rows: [
        row("Shipment reference", shipment.shipment_ref, after.shipment_ref),
        row("Units shipped", quantities.fulfilled_units, after.fulfilled_units),
        ...(ack.ack ? [row("Warehouse acknowledgement", "Acknowledged", ack.ack)] : []),
        ...lines.map((l) => ({ label: l.sku, source: `${l.fulfilled} shipped`, target: `${l.ordered} ordered`, match: l.fulfilled === l.ordered ? ("match" as const) : ("differs" as const) })),
      ],
    }
  }
  return null
}

export interface DocumentCheck { type: string; format: string; size: number; sha256: string; match: Match }

/** Each source document's fingerprint beside what the supplier portal reported holding. */
export function documents(steps: Step[], approval?: Approval): DocumentCheck[] {
  const listed = (output(steps, "check_documents").files ?? approval?.payload.bound?.["steps.check_documents.output.files"] ?? []) as
    { doc_type: string; content_type: string; size: number; sha256: string }[]
  const held = ["finalize", "read_registration", "confirm_documents", "read_portal"]
    .map((id) => object(output(steps, id).portal).held as { sha256: string; doc_type: string }[] | undefined)
    .find((list) => list && list.length > 0) ?? []
  return listed.map((d) => ({
    type: humanize(d.doc_type),
    format: d.content_type.split("/")[1]!.toUpperCase(),
    size: d.size,
    sha256: d.sha256,
    match: held.some((h) => h.sha256 === d.sha256) ? "match" : held.some((h) => h.doc_type === d.doc_type) ? "differs" : "unwritten",
  }))
}
