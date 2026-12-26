export interface Me { tenant_id: string; name: string; display_name: string; roles: string[]; permissions: string[] }
export interface Page<T> { items: T[]; total: number; limit: number; offset: number }
export interface Run {
  id: string; workflow_id: string; business_key: string; state: string; result: string | null; error_category: string | null;
  trigger_source: string | null; created_at: string; finished_at: string | null; duration_s: number | null;
}
export interface Execution {
  id: string; workflow_id: string; business_key: string; state: string; output: Record<string, unknown> | null; error_category: string | null;
  error_message: string | null; created_at: string; finished_at: string | null; input: Record<string, unknown>;
  waiting_on: { reason: string; execution_id: string; state: string } | null;
}
export interface Step { step_id: string; state: string; output: Record<string, unknown> | null; attempt_count: number; error_category: string | null; updated_at: string }
export interface Summary {
  workflow_version: number; duration_s: number | null;
  steps: { step_id: string; state: string; action: string | null; connection: string | null; attempts: { attempt_no: number; state: string; error_category: string | null }[]; reconciled: boolean }[];
  intents: { step_id: string; state: string }[];
  reconciliation: { step_id: string; determination: string; created_at: string }[];
}
export interface Evidence { id: string; step_id: string; kind: string; summary: unknown; created_at: string }
export interface Approval {
  id: string; execution_id: string; step_id: string; workflow_id: string; business_key: string; operation: string; connection: string;
  payload: { bound?: Record<string, unknown>; fields?: Record<string, unknown>; path_params?: Record<string, unknown>; body?: Record<string, unknown>; display_shortened?: boolean };
  risk: string; policy: string; requires_distinct: boolean; status: string; created_at: string; expires_at: string;
  decided_by_name: string | null; decided_at: string | null; reason: string | null;
}
export interface Item { step?: string; record?: string; connection?: string }
export interface Exception {
  id: string; execution_id: string; workflow_id: string; category: string; business_key: string; status: string;
  completed: Item[]; pending: Item[]; uncertain: Item[]; options: string[]; created_at: string; updated_at: string;
}
export interface Workflow { workflow_id: string; published_version: number; name: string; description: string; versions: number; executions: Record<string, number> }
export interface Graph { nodes: { id: string; action: string; description: string; connection: string | null; mutating: boolean; approval_policy: string | null }[] }
export interface Connection { name: string; kind: string; connector: string; base_origin: string; allowed_methods: string[]; status: string; version: number }
export interface Statistics { workflows: { workflow_id: string; total: number; states: Record<string, number>; assistance: { zero_touch: number; approval_assisted: number } }[] }
