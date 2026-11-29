// Typed client for the PaperTrail backend (proxied by Vite). No secrets live in the browser.

export type Dataset = 'practice' | 'final'

export interface Check { id: string; label: string; ok: boolean; required: boolean }
export interface CaseBrief {
  person_id: string; name: string; title: string; rank: number; score: number
  verdict: 'knowing' | 'unclear' | 'innocent'; confidence: number; independent_signals: number
  reasons: string[]; model_tier: number; documents: number; findings: number
  pattern: string; at_stake: number | null; units: number; checks: Check[]
}
export interface Signal {
  rule_id: string; family: string; severity: string; role: string; weight: number; contribution: number
  explanation: string; entry_ids: string[]; n_entries: number; amount: number | null
}
export interface Finding {
  kind: string; strength: 'strong' | 'medium' | 'weak'; entry_id: string | null
  document_id: string | null; doc_type: string; text: string
}
export interface CaseDoc { document_id: string; filename: string; doc_type: string; entries: string[]; status: string }
export interface Cleared { person_id: string; name: string; title: string; n_entries: number; reason: string }
export interface TokenStep {
  step: string; tier: number; model: string; calls: number; tokens_in: number; tokens_out: number
  cost_usd: number; latency_ms: number; errors: number; cached?: number
}
export interface JobLine { ts: string; stage: string; level: 'info' | 'detail' | 'warn' | 'error'; text: string }
export interface JobLive { pbc_requests: number; units: number; downloads: number; api_errors: number; llm_calls: number
  tokens: number; cost_usd: number; recent: { ts: string; kind: 'api' | 'llm'; text: string }[]; busy?: boolean }
export interface Job {
  id?: string; label?: string
  dataset: Dataset; status: 'idle' | 'running' | 'done' | 'failed' | 'stopped'; stage?: string; stages: string[]
  done_stages: string[]; skipped: string[]; lines: JobLine[]; started?: string; finished?: string | null
  use_model?: boolean; spend?: boolean; summary?: { cases?: number; proven?: number; drafts?: number; units?: number; budget?: number; units_before?: number; units_this_run?: number }
  live?: JobLive
}
export interface RulesetView { ran: boolean; ready: boolean; money_rules: string[]; acts: string[]; red: string[]; amber: string[]; green: string[]; our_verdict?: string; facts: string[] }
export interface TeamView { ran: boolean; red: string[]; amber: string[]; green: string[]; agrees: boolean | null; facts: string[] }
export interface CaseDetail extends Omit<CaseBrief, 'reasons' | 'model_tier' | 'documents' | 'findings' | 'pattern' | 'at_stake' | 'checks'> {
  status: string; employee_no: string | null; department: string | null
  tier0: { verdict: string; confidence: number; reasons: string[]; key_findings: number[]; checks: Check[] }
  model: { tier: number; name: string; output: Record<string, unknown> | null }
  signals: Signal[]; benefit: { type: string; entry_ids: string[] }[]
  cleared_nearby: Cleared[]; also_involved: { person_id: string; name: string; reason?: string }[]
  documents: CaseDoc[]; findings: Finding[]; team_engine?: TeamView; ruleset?: RulesetView | null
  tokens: { steps: TokenStep[]; tokens_in: number; tokens_out: number; cost_usd: number; calls: number }
}
export interface Draft {
  draft_id: string; dataset: Dataset; person_id: string; name: string; employee_id: string | null
  transaction_ids: string[]; document_ids: string[]; reasoning: string; reasoning_source: string
  verdict: string; confidence: number; rules: string[]; status: string; approved_by: string | null
  accusation_id: string | null; correct: boolean | null; response: Record<string, unknown> | null
}
export interface Efficiency {
  dataset: Dataset; units: number; budget: number; budget_scope: string; requested_ids: number; documents: number
  documents_downloaded?: number; documents_read?: number; units_all_tokens?: number
  tokens: number; cost_usd: number; llm_calls: number; steps: TokenStep[]; models: Record<string, string>
  per_case: Record<string, { tokens: number; cost_usd: number }>
  per_person?: { person_id: string; name: string; verdict: string; calls: number; tokens: number; cost_usd: number;
                 steps: { step: string; model: string; tokens: number }[] }[]
}
export interface JudgeOne {
  person_id: string; name: string; verdict: string; confidence: number; rules_verdict: string
  model_verdict?: string; model: string; model_tier: number
  tokens: { steps: TokenStep[]; tokens_in: number; tokens_out: number; cost_usd: number; calls: number }
}
export interface LedgerEntry {
  entry: Record<string, unknown> & { entry_id: string; line_rows: number[] }
  source: { file: string | null; rows: number[] }
  lines: Record<string, unknown>[]
  documents: { document_id: string; filename: string; content_type: string; verified: boolean }[]
}
export interface PlanEntry { entry_id: string; voi: number; why: string[]; shared_with: string[]; primary_rule: string }
export interface TriageVote { model: string; combined: number; priority: number | null; worth: boolean | null; reason: string }
export interface Plan {
  plan_id: string; dataset: Dataset; units: number; budget: number; spent: number; remaining_after: number
  suspects: { rank: number; person_id: string; name: string; title: string; status: string; score: number; new_units: number; entries: PlanEntry[]; triage: TriageVote | null }[]
  skipped: { person_id: string; name: string; reason: string }[]
  transaction_ids: string[]
}
export interface Rule { rule_id: string; title: string; severity: string; standard: string; targets: string; innocent: string }
export interface Screening { run: { run_at: string; entries: number; duration_ms: number } | null }
export interface RunLog {
  by_endpoint: { method: string; endpoint: string; status: number; calls: number; units: number; first: string; last: string }[]
  recent: { ts: string; method: string; endpoint: string; status: number; units: number; ids: number; duration_ms: number; error: string }[]
  tokens: { steps: TokenStep[]; tokens_in: number; tokens_out: number; cost_usd: number; calls: number }
  units_by_token?: { token: string; units: number; calls: number }[]; failed_downloads?: number
}
export interface AuditType { doc_type: string; documents: number; min_coverage: number | null; spot_agreement: number | null; filled: number; flagged: number; fields_added: string[] }
export interface Remote { accusations: { accusation_id: string; name: string; employee_id: string; correct: boolean | null }[] }

// Requests that change state carry this header; the backend also checks the Origin (dashboard only).
const UI = { 'X-PaperTrail-UI': '1' }

async function call<T>(method: string, url: string, body?: unknown): Promise<T> {
  const r = await fetch(url, {
    method,
    headers: { ...UI, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `${r.status} ${r.statusText}`)
  return data as T
}

const enc = encodeURIComponent

export const api = {
  cases: (ds: Dataset) => call<CaseBrief[]>('GET', `/cases/${ds}`),
  case: (ds: Dataset, id: string) => call<CaseDetail>('GET', `/cases/${ds}/${enc(id)}`),
  drafts: (ds: Dataset) => call<Draft[]>('GET', `/accuse/${ds}/drafts`),
  makeDraft: (ds: Dataset, id: string) => call<Draft>('POST', `/accuse/${ds}/drafts/${enc(id)}`),
  review: (draftId: string) => call<{ draft: Draft; approval_token: string }>('POST', `/accuse/drafts/${draftId}/review`),
  approve: (draftId: string, body: { approval_token: string; typed_name: string; approved_by: string }) =>
    call<Draft>('POST', `/accuse/drafts/${draftId}/approve`, body),
  // auditor edits an open draft: rewrite reasoning, REMOVE entries / documents (never add); sends nothing
  editDraft: (draftId: string, body: { by: string; reasoning?: string; transaction_ids?: string[]; document_ids?: string[] }) =>
    call<Draft>('POST', `/accuse/drafts/${draftId}/edit`, body),
  reject: (draftId: string, by: string) => call<Draft>('POST', `/accuse/drafts/${draftId}/reject`, { by }),
  withdraw: (draftId: string) => call<Draft>('POST', `/accuse/drafts/${draftId}/withdraw`),
  remote: (ds: Dataset) => call<Remote>('GET', `/accuse/${ds}/remote`),
  efficiency: (ds: Dataset) => call<Efficiency>('GET', `/efficiency/${ds}`),
  // rules + Gemini judge for ONE case (0 units: uses documents already held)
  judgeOne: (ds: Dataset, person: string) => call<JudgeOne>('POST', `/cases/${ds}/${enc(person)}/judge`),
  entry: (ds: Dataset, id: string) => call<LedgerEntry>('GET', `/ledger/${ds}/entries/${enc(id)}`),
  screening: (ds: Dataset) => call<Screening>('GET', `/screening/${ds}`),
  // per-engine screening timing (DuckDB default, ClickHouse alongside)
  screeningMetrics: (ds: Dataset) => call<ScreeningMetrics>('GET', `/metrics/screening?dataset=${ds}`),
  // full screening on ClickHouse: load + every rule + parity with DuckDB (0 units, 0 tokens)
  clickhouseScreen: (ds: Dataset) => call<EngineRun>('POST', `/clickhouse/${ds}/screen`),
  rules: () => call<Rule[]>('GET', '/screening/rules'),
  // DRY RUN: nothing is requested; a person filter gives a plan for that one person
  plan: (ds: Dataset, person?: string) => call<Plan>('GET', `/docs/${ds}/plan${person ? `?person=${enc(person)}` : ''}`),
  // spends metered units: only called after the reviewer confirms the exact unit count
  executePlan: (ds: Dataset, planId: string) => call<Record<string, unknown>>('POST', `/docs/${ds}/plans/${planId}/execute?confirm=true`),
  // rules-only re-run (no model, no units): screening -> ranking -> cases
  rerun: async (ds: Dataset) => {
    await call('POST', `/screening/${ds}/run`)
    await call('POST', `/suspects/${ds}/run`)
    return call('POST', `/cases/${ds}/run?use_model=false`)
  },
  // pre-PBC model vote (0 units, tokens logged); the plan re-orders / vetoes by it
  triage: (ds: Dataset) => call<{ triaged: number; vetoed: string[] }>('POST', `/triage/${ds}/run`),
  // ---- pipeline steps (Pipeline page). None of these spends units except executePlan. ----
  ingest: (ds: Dataset) => call<{ tables?: unknown[]; ledger_rows?: number; [k: string]: unknown }>('POST', `/admin/ingest/${ds}`),
  screenRun: (ds: Dataset) => call<Record<string, unknown>>('POST', `/screening/${ds}/run`),
  clickhouseLoad: (ds: Dataset) => call<{ tables?: unknown[]; ms?: number; [k: string]: unknown }>('POST', `/clickhouse/${ds}/load`),
  suspectsRun: (ds: Dataset) => call<{ suspects: number; cleared: number; duration_ms: number }>('POST', `/suspects/${ds}/run`),
  triageList: (ds: Dataset) => call<{ person_id: string; name: string; vetoed: boolean; combined: number }[]>('GET', `/triage/${ds}`),
  casesRun: (ds: Dataset, useModel: boolean) =>
    call<{ extraction: Record<string, unknown>; cases: CaseBrief[] }>('POST', `/cases/${ds}/run?use_model=${useModel}`),
  pipeline: (ds: Dataset) => call<Job>('GET', `/pipeline/${ds}`),
  pipelineRun: (ds: Dataset, useModel: boolean, spend: boolean, fresh = true) =>
    call<Job>('POST', `/pipeline/${ds}/run?use_model=${useModel}&spend=${spend}&confirm=${spend}&fresh=${fresh}`),
  pipelineStep: (ds: Dataset, step: string, useModel = true) => call<Job>('POST', `/pipeline/${ds}/step/${step}?use_model=${useModel}`),
  job: (id: string) => call<Job>('GET', `/pipeline/job/${id}`),
  finalRules: (ds: Dataset, maxUnits: number) => call<Job>('POST', `/pipeline/${ds}/finalrules?max_units=${maxUnits}&confirm=true`),
  downloadMissing: (ds: Dataset) => call<{ downloaded: number; failed: number }>('POST', `/docs/${ds}/download-missing`),
  pipelineStop: (ds: Dataset) => call<Job>('POST', `/pipeline/${ds}/stop`),
  draftAll: (ds: Dataset) => call<Draft[]>('POST', `/accuse/${ds}/drafts`),
  extractAudit: (ds: Dataset) => call<{ types: AuditType[] }>('GET', `/extract/${ds}/audit`),
  runlog: (ds: Dataset) => call<RunLog>('GET', `/runlog/${ds}`),
  authStatus: () => call<{ enabled: boolean; user: string | null; vonage_configured: boolean; warning: string | null }>('GET', '/auth/status'),
  // request_id = SMS sent; user = signed in directly (DEV: VONAGE_ENABLED=false skips the SMS step)
  authStart: (name: string, password: string) => call<{ request_id?: string; user?: string }>('POST', '/auth/start', { name, password }),
  authCheck: (request_id: string, code: string) => call<{ user: string }>('POST', '/auth/check', { request_id, code }),
  logout: () => call<{ ok: boolean }>('POST', '/auth/logout'),
  docUrl: (ds: Dataset, docId: string) => `/docs/${ds}/documents/${enc(docId)}/file`,
}

export const money = (n: number | null | undefined) =>
  n == null ? '' : n.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 })

export type EngineRule = { rule_id: string; status: string; hits: number; duration_ms: number; parity?: string; reason: string }
export type EngineRun = {
  engine: 'duckdb' | 'clickhouse'; headline: string; ledger_rows: number; rules_ok: number; rules_total: number
  rules_ms: number; total_ms: number; entries?: number; load_ms?: number; parity_ok?: number; parity_diff?: number; run_at?: string; rules: EngineRule[]
}
export type ScreeningMetrics = { dataset: string; engines: Partial<Record<'duckdb' | 'clickhouse', EngineRun>> }
