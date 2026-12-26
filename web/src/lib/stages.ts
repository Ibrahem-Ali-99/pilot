import { WRITES } from "@/explain"
import type { Step } from "@/types"

export const STAGES = ["Read", "Check", "Write", "Approve", "Verify"] as const
export type Stage = (typeof STAGES)[number]

// Steps that only look at what was just written, to prove it.
const PROOF = /^(readback|crm_readback|oms_readback|ack_readback|confirm_documents|read_registration|fetch_registration|read_sync|final_sync)$|^verify_/
const READ = /^(fetch_|lookup_|read_)/

export const stageOf = (step: string): Stage => (WRITES.includes(step) ? "Write" : PROOF.test(step) ? "Verify" : READ.test(step) ? "Read" : "Check")

export type Progress = "done" | "waiting" | "stopped" | "failed" | "unneeded" | "unreached"

/** Where one stage of a run stands, from its steps and, for Approve, from the request. */
export function progress(stage: Stage, steps: Step[], approval: string | undefined, finished: boolean, succeeded: boolean, failure: boolean): Progress {
  if (stage === "Approve") {
    if (approval === "CONSUMED") return "done"
    if (approval === "PENDING") return "waiting"
    if (approval === "REJECTED" || approval === "EXPIRED") return "stopped"
    return succeeded ? "unneeded" : "unreached"
  }
  const mine = steps.filter((s) => stageOf(s.step_id) === stage && s.state !== "SKIPPED")
  if (mine.some((s) => s.state === "FAILED")) return failure ? "failed" : "stopped"
  if (mine.length > 0 && mine.every((s) => s.state === "SUCCEEDED")) return "done"
  if (mine.length > 0) return "waiting"
  if (succeeded) return "unneeded"
  return finished ? "unreached" : "waiting"
}
