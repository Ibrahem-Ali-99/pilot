// Plain-language readings of persisted facts. Nothing here guesses: an unknown value is shown as it is.
export const WORKFLOWS: Record<string, string> = {
  register_customer: "Customer registration",
  sync_fulfillment: "Order fulfilment",
  register_supplier: "Supplier registration",
};
export const workflowName = (id: string) => WORKFLOWS[id] ?? id;

// Short internal names, written out for readers.
const NAMES: Record<string, string> = { oms: "order system", crm: "CRM", id: "ID", ack: "acknowledge", readback: "read-back" };

export const humanize = (value: string) => {
  const words = value.replace(/[._]/g, " ").trim().toLowerCase().split(" ").map((w) => NAMES[w] ?? w).join(" ");
  return words.charAt(0).toUpperCase() + words.slice(1);
};

// "stop" is a deliberate, safe stop. "fail" is a real failure: something that should have worked did not.
export type Tone = "good" | "wait" | "stop" | "fail" | "plain";

const STATES: Record<string, [string, Tone]> = {
  PENDING: ["Queued", "plain"], RUNNING: ["Running", "plain"], RETRY_WAIT: ["Retrying", "plain"],
  AWAITING_APPROVAL: ["Waiting for approval", "wait"], RECONCILIATION_REQUIRED: ["Outcome not proven", "wait"],
  SUCCEEDED: ["Verified", "good"], FAILED: ["Stopped", "stop"], CANCELLED: ["Cancelled", "plain"],
};
const BROKEN = ["NETWORK", "TIMEOUT", "AUTHENTICATION", "AUTHORIZATION", "RATE_LIMITED", "INVALID_RESPONSE", "REJECTED", "TARGET_NOT_RESOLVED", "BROWSER_CRASH", "TRANSIENT", "INTERNAL", "UNCERTAIN_OUTCOME"];
export const isFailure = (category: string | null | undefined) => !!category && BROKEN.includes(category);
export const stateLabel = (state: string, category?: string | null): [string, Tone] =>
  state === "FAILED" && isFailure(category) ? ["Failed", "fail"] : (STATES[state] ?? [humanize(state), "plain"]);

// Each pair: one line for lists, the full sentence for the run page.
type Reading = [string, string];
const RESULTS: Record<string, Reading> = {
  registered: ["Created and confirmed", "The record was created in the target application and confirmed by reading it back."],
  linked: ["Linked to an existing record", "An identical record already existed, so it was linked. Nothing was duplicated."],
  already_registered: ["Already registered", "It was already registered. Nothing new was created."],
  full: ["Shipment recorded", "The whole shipment was recorded on the order, acknowledged and confirmed by reading it back."],
  partial: ["Part shipment recorded", "Part of the order shipped. The order was marked partial and confirmed by reading it back."],
  ack_only: ["Acknowledgement recorded", "The order was already up to date. Only the missing warehouse acknowledgement was recorded."],
  already_synced: ["Already up to date", "The order was already up to date. Nothing was written."],
  no_shipment: ["Nothing shipped yet", "Nothing has shipped yet. Nothing was written."],
};
const FAILURES: Record<string, Reading> = {
  VALIDATION: ["Source record failed the rules", "The source record did not meet the rules, so nothing was submitted."],
  CONFLICT: ["Records disagree", "The records disagree, so PILOT stopped for a person to look."],
  APPROVAL_REJECTED: ["Approver rejected it", "The approver rejected the request. The protected action was not performed."],
  APPROVAL_EXPIRED: ["Nobody decided in time", "Nobody decided in time. The protected action was not performed."],
  QUEUE_EXPIRED: ["Waited too long to start", "It waited too long to start. Nothing was read or written."],
  TIMEOUT: ["Ran out of time", "It ran out of time."],
  TARGET_NOT_RESOLVED: ["Screen not as expected", "A screen did not look as expected, so PILOT did not click anything."],
  UNCERTAIN_OUTCOME: ["Retries ran out, not applied", "The retries ran out. PILOT established that the last write had not been applied."],
};

function reading(state: string, result: unknown, category: string | null): Reading {
  if (state === "SUCCEEDED") return (typeof result === "string" && RESULTS[result]) || ["Completed and verified", "The work was done and confirmed by reading it back."];
  if (state === "FAILED") return (category && FAILURES[category]) || ["Run stopped", "The run stopped. The technical details say why."];
  if (state === "AWAITING_APPROVAL") return ["Needs a person's decision", "PILOT has prepared the action and is waiting for a person to decide. The protected action has not happened."];
  if (state === "RECONCILIATION_REQUIRED") return ["Write not proven yet", "PILOT cannot prove whether a write happened. It will not repeat it until the other application has been checked."];
  if (state === "CANCELLED") return ["Cancelled by a person", "A person cancelled this run."];
  if (state === "PENDING") return ["Not started yet", "Queued. Nothing has been read or written yet."];
  return ["In progress", "In progress."];
}
// Why a run is waiting for a person.
const EXCEPTIONS: Record<string, string> = {
  required_approval: "Waiting for approval", unknown_external_commit: "Write not proven", revoked_authorization: "Approval or permission refused",
  conflicting_external_record: "Records disagree", unresolved_mapping: "Field mapping needed", unsupported_interface: "Screen not as expected",
  validation_failure: "Record failed the rules", connection_failure: "Application unreachable", partial_synchronization: "Only partly done", other_failure: "Did not finish",
}
export const exceptionLabel = (category: string) => EXCEPTIONS[category] ?? humanize(category)

// The customer workflow reports the path it took instead of a result.
export const resultOf = (output: Record<string, unknown> | null) => output?.result ?? (output?.path === "register" ? "registered" : output?.path === "link" ? "linked" : null)

export const brief = (state: string, result: unknown, category: string | null) => reading(state, result, category)[0];
export const explain = (state: string, result: unknown, category: string | null) => reading(state, result, category)[1];

// What each step does, in words a client can follow. [title, application it reads or changes].
export const STEPS: Record<string, [string, string?]> = {
  fetch_customer: ["Read the approved customer", "CRM"], validate_customer: ["Check the customer record"], lookup_existing: ["Search the portal for this customer", "portal"],
  decide: ["Decide what needs doing"], stop_conflict: ["Stop because the records disagree"], lookup_recon: ["Check whether the earlier write happened", "application"],
  register: ["Register the customer", "portal"], readback: ["Read the new record back", "portal"], verify_registration: ["Confirm the registration matches"],
  read_crm_sync: ["Read the CRM again", "CRM"], update_crm: ["Record the registration in the CRM", "CRM"], crm_readback: ["Read the CRM back", "CRM"], verify_crm: ["Confirm the CRM matches"],
  fetch_supplier: ["Read the supplier", "procurement system"], validate_supplier: ["Check the supplier record"], fetch_documents: ["List the supplier's documents", "procurement system"],
  check_documents: ["Check each document", "procurement system"], lookup_portal: ["Search the portal for this supplier", "supplier portal"], read_portal: ["Read the portal record", "supplier portal"],
  claim_tax_identity: ["Make sure the tax number is not already used"], create_profile: ["Create the supplier draft", "supplier portal"], save_contact: ["Save the contact details", "supplier portal"],
  upload_documents: ["Attach the checked documents", "supplier portal"], confirm_documents: ["Read the draft and documents back", "supplier portal"], verify_uploads: ["Confirm the documents match"],
  finalize: ["Finalise the registration", "supplier portal"], read_registration: ["Read the registered record back", "supplier portal"], fetch_registration: ["Check the number held in procurement", "procurement system"],
  sync_conflict: ["Stop because procurement disagrees"], read_sync: ["Check the number held in procurement", "procurement system"], set_registration: ["Record the registration number", "procurement system"],
  final_sync: ["Read the number back", "procurement system"], verify_sync: ["Confirm both systems match"],
  fetch_order: ["Read the order", "order system"], validate_order: ["Check the order"], fetch_state: ["Read what the order system already holds", "order system"],
  lookup_shipment: ["Read the shipment", "warehouse portal"], compare: ["Compare the order with the shipment"], read_state: ["Read the order system again", "order system"],
  preflight_ack: ["Make sure the warehouse can be acknowledged", "warehouse portal"], update_oms: ["Record the shipment on the order", "order system"], oms_readback: ["Read the order back", "order system"],
  verify_oms: ["Confirm the order matches"], ack_warehouse: ["Acknowledge in the warehouse", "warehouse portal"], ack_readback: ["Read the acknowledgement back", "warehouse portal"], verify_ack: ["Confirm the acknowledgement"],
};
export const stepTitle = (id: string) => STEPS[id]?.[0] ?? humanize(id);
export const WRITES = ["register", "update_crm", "create_profile", "save_contact", "upload_documents", "finalize", "set_registration", "update_oms", "ack_warehouse"];

const parse = (value: string) => new Date(value.replace(" ", "T").replace(/\+00$/, "+00:00"));
export const when = (value: string | null) => {
  if (!value) return "not yet";
  const date = parse(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
};
export const clock = (value: string) => {
  const date = parse(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
};
