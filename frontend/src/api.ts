// Typed client for the PaperTrail backend (proxied by Vite). No secrets live in the browser.

export type Dataset = 'practice' | 'final'

export interface CaseBrief {
  person_id: string; name: string; title: string; rank: number; score: number
  verdict: 'knowing' | 'unclear' | 'innocent'; confidence: number; independent_signals: number
  reasons: string[]; model_tier: number; documents: number; findings: number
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
  cost_usd: number; latency_ms: number; errors: number
}
export interface CaseDetail extends Omit<CaseBrief, 'reasons' | 'model_tier' | 'documents' | 'findings'> {
  status: string
  tier0: { verdict: string; confidence: number; reasons: string[]; key_findings: number[] }
  model: { tier: number; name: string; output: Record<string, unknown> | null }
  signals: Signal[]; benefit: { type: string; entry_ids: string[] }[]
  cleared_nearby: Cleared[]; also_involved: { person_id: string; name: string; reason?: string }[]
  documents: CaseDoc[]; findings: Finding[]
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
  tokens: number; cost_usd: number; llm_calls: number; steps: TokenStep[]; models: Record<string, string>
  per_case: Record<string, { tokens: number; cost_usd: number }>
}
export interface LedgerEntry {
  entry: Record<string, unknown> & { entry_id: string; line_rows: number[] }
  source: { file: string | null; rows: number[] }
  lines: Record<string, unknown>[]
  documents: { document_id: string; filename: string; content_type: string; verified: boolean }[]
}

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

export const api = {
  cases: (ds: Dataset) => call<CaseBrief[]>('GET', `/cases/${ds}`),
  case: (ds: Dataset, id: string) => call<CaseDetail>('GET', `/cases/${ds}/${encodeURIComponent(id)}`),
  drafts: (ds: Dataset) => call<Draft[]>('GET', `/accuse/${ds}/drafts`),
  makeDraft: (ds: Dataset, id: string) => call<Draft>('POST', `/accuse/${ds}/drafts/${encodeURIComponent(id)}`),
  review: (draftId: string) => call<{ draft: Draft; approval_token: string }>('POST', `/accuse/drafts/${draftId}/review`),
  approve: (draftId: string, body: { approval_token: string; typed_name: string; approved_by: string }) =>
    call<Draft>('POST', `/accuse/drafts/${draftId}/approve`, body),
  reject: (draftId: string, by: string) => call<Draft>('POST', `/accuse/drafts/${draftId}/reject`, { by }),
  withdraw: (draftId: string) => call<Draft>('POST', `/accuse/drafts/${draftId}/withdraw`),
  efficiency: (ds: Dataset) => call<Efficiency>('GET', `/efficiency/${ds}`),
  entry: (ds: Dataset, id: string) => call<LedgerEntry>('GET', `/ledger/${ds}/entries/${encodeURIComponent(id)}`),
  authStatus: () => call<{ enabled: boolean; user: string | null; vonage_configured: boolean; warning: string | null }>('GET', '/auth/status'),
  authStart: (name: string) => call<{ request_id: string }>('POST', '/auth/start', { name }),
  authCheck: (request_id: string, code: string) => call<{ user: string }>('POST', '/auth/check', { request_id, code }),
  logout: () => call<{ ok: boolean }>('POST', '/auth/logout'),
  docUrl: (ds: Dataset, docId: string) => `/docs/${ds}/documents/${encodeURIComponent(docId)}/file`,
}

export const money = (n: number | null | undefined) =>
  n == null ? '' : n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
