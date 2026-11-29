import { useCallback, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { api, money } from './api'
import type { AuditType, CaseBrief, CaseDetail, Check, Dataset, Draft, Efficiency, Finding, LedgerEntry, Plan, Remote, Rule, JudgeOne, RunLog, Screening, ScreeningMetrics } from './api'
import './App.css'

// PaperTrail auditor UI: Overview -> Case (evidence trail) -> Sign-off. Every number comes from the backend.
// Hash routes: #/overview  #/case/<person_id>  #/signoff/<person_id>  #/runlog

type Route = { view: 'overview' } | { view: 'case'; id: string } | { view: 'signoff'; id?: string } | { view: 'runlog' }
type Viewer = { kind: 'entry'; id: string } | { kind: 'doc'; id: string; name: string } | null

function parseHash(): Route {
  const [, view, id] = window.location.hash.replace(/^#/, '').split('/')
  if (view === 'case' && id) return { view: 'case', id: decodeURIComponent(id) }
  if (view === 'signoff') return { view: 'signoff', id: id ? decodeURIComponent(id) : undefined }
  if (view === 'runlog') return { view: 'runlog' }
  return { view: 'overview' }
}
const go = (path: string) => { window.location.hash = path }

interface Shared {
  ds: Dataset; cases: CaseBrief[]; drafts: Draft[]; eff: Efficiency | null; rules: Rule[]
  draftBy: Record<string, Draft>; reload: () => Promise<void>; tech: boolean; open: (v: Viewer) => void
}

function App() {
  const [ds, setDs] = useState<Dataset>('practice')
  const [route, setRoute] = useState<Route>(parseHash())
  const [cases, setCases] = useState<CaseBrief[]>([])
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [eff, setEff] = useState<Efficiency | null>(null)
  const [rules, setRules] = useState<Rule[]>([])
  const [tech, setTech] = useState(false)
  const [viewer, setViewer] = useState<Viewer>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    const f = () => setRoute(parseHash())
    window.addEventListener('hashchange', f)
    return () => window.removeEventListener('hashchange', f)
  }, [])
  useEffect(() => { api.rules().then(setRules).catch(() => setRules([])) }, [])

  const reload = useCallback(async () => {
    setError('')
    try {
      const [c, d, e] = await Promise.all([api.cases(ds), api.drafts(ds), api.efficiency(ds)])
      setCases(c); setDrafts(d); setEff(e)
    } catch (err) { setError(String((err as Error).message)) }
  }, [ds])
  useEffect(() => { void reload() }, [reload])

  const draftBy = useMemo(() => {
    const m: Record<string, Draft> = {}
    for (const d of drafts) if (!m[d.person_id] || d.status !== 'rejected') m[d.person_id] = d
    return m
  }, [drafts])

  const sh: Shared = { ds, cases, drafts, eff, rules, draftBy, reload, tech, open: setViewer }
  const caseId = route.view === 'case' ? route.id : route.view === 'signoff' ? route.id : undefined
  const nav = (label: string, path: string, active: boolean) =>
    <a href={`#${path}`} className={active ? 'on' : ''} aria-current={active ? 'page' : undefined}>{label}</a>

  return (
    <div className="app">
      <header className="top">
        <div className="brand">
          <span className="logo">PaperTrail</span>
          <span className="ctx">Cortea Audit Quality Agent · {ds} dataset</span>
        </div>
        <nav aria-label="Main">
          {nav('Overview', '/overview', route.view === 'overview')}
          {nav('Cases', caseId ? `/case/${encodeURIComponent(caseId)}` : '/overview', route.view === 'case')}
          {nav('Sign-off', caseId ? `/signoff/${encodeURIComponent(caseId)}` : '/signoff', route.view === 'signoff')}
          {nav('Run log', '/runlog', route.view === 'runlog')}
        </nav>
        <div className="tools">
          <div className="seg" role="group" aria-label="Dataset">
            {(['practice', 'final'] as Dataset[]).map((d) => (
              <button key={d} className={d === ds ? 'on' : ''} onClick={() => { setDs(d); go('/overview') }}>{d}</button>
            ))}
          </div>
          <label className="techtoggle"><input type="checkbox" checked={tech} onChange={(e) => setTech(e.target.checked)} /> Show tech</label>
          <AuthBox />
        </div>
      </header>
      {error && <div className="banner bad">{error}</div>}
      <main className="page">
        {route.view === 'overview' && <Overview sh={sh} />}
        {route.view === 'case' && <CaseView key={`${ds}-${route.id}`} sh={sh} personId={route.id} />}
        {route.view === 'signoff' && (route.id
          ? <SignOff key={`${ds}-${route.id}`} sh={sh} personId={route.id} />
          : <SignOffList sh={sh} />)}
        {route.view === 'runlog' && <RunLogView sh={sh} />}
      </main>
      {viewer && <Drawer ds={ds} v={viewer} onClose={() => setViewer(null)} open={setViewer} />}
    </div>
  )
}

// ---------- small pieces ----------

function Tech({ on, children, inline }: { on: boolean; children: ReactNode; inline?: boolean }) {
  return on ? <div className={`tech ${inline ? 'inline' : ''}`}>{children}</div> : null
}

type Pill = { text: string; cls: string }
function statusOf(c: { verdict: string; checks?: Check[] }, d?: Draft): Pill {
  if (d && d.status === 'submitted') {
    if (d.correct === true) return { text: 'Accused · correct', cls: 'ok' }
    if (d.correct === false) return { text: 'Accused · wrong', cls: 'wrong' }
    return { text: 'Accused · awaiting', cls: 'open' }
  }
  if (d && d.status === 'rejected') return { text: 'Rejected', cls: 'weak' }
  if (c.verdict === 'knowing') return { text: d ? 'Ready to sign' : 'Proven', cls: 'ready' }
  if (c.verdict === 'innocent') return { text: 'Cleared', cls: 'weak' }
  const ck = Object.fromEntries((c.checks ?? []).map((x) => [x.id, x.ok]))
  if (ck.not_lookalike === false) return { text: 'Look-alike', cls: 'weak' }
  if (ck.document && !ck.two_signals) return { text: 'Needs 2nd signal', cls: 'need' }
  if (ck.two_signals && !ck.document) return { text: 'Needs document', cls: 'need' }
  return { text: 'Weak', cls: 'weak' }
}
const PillTag = ({ p }: { p: Pill }) => <span className={`pill ${p.cls}`}>{p.text}</span>

function Dots({ checks }: { checks: Check[] }) {
  const ok = checks.filter((c) => c.ok).length
  return <span className="dots" aria-label={`${ok} of ${checks.length} proof points`} title={checks.map((c) => `${c.ok ? '✓' : '✕'} ${c.label}`).join('\n')}>
    {checks.map((c, i) => <span key={i} className={c.ok ? 'on' : ''}>{c.ok ? '●' : '○'}</span>)}
  </span>
}

function Stat({ label, value, sub, tone, bar }: { label: string; value: ReactNode; sub?: ReactNode; tone?: string; bar?: number }) {
  return (
    <div className="card stat">
      <div className="k">{label}</div>
      <div className={`v ${tone ?? ''}`}>{value} {sub && <span className="sub">{sub}</span>}</div>
      {bar != null && <div className="bar" aria-hidden="true"><div style={{ width: `${Math.min(100, bar)}%` }} /></div>}
    </div>
  )
}

function useAsync<T>(fn: () => Promise<T>, deps: unknown[]): [T | null, string, () => void] {
  const [v, setV] = useState<T | null>(null)
  const [err, setErr] = useState('')
  const [n, setN] = useState(0)
  useEffect(() => {
    let live = true
    setErr('')
    fn().then((x) => { if (live) setV(x) }).catch((e) => { if (live) setErr(String((e as Error).message)) })
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, n])
  return [v, err, () => setN((x) => x + 1)]
}

// ---------- Gemini: model per step, tokens per case ----------

const STEP_LABEL: Record<string, string> = {
  extract: 'Read scans / images (vision)', extract_audit: 'Reading check (spot checks + fills)', triage: 'Who gets documents',
  judge: 'Judge one suspect', judge_escalated: 'Second opinion (low confidence)', reasoning: 'Accusation reasoning text',
  connection_check: 'Connection check',
}

function ModelPanel({ sh }: { sh: Shared }) {
  const { eff, tech } = sh
  if (!eff) return null
  const people = eff.per_person ?? []
  return (
    <div className="split">
      <section className="card main" aria-labelledby="mps">
        <h2 id="mps">Model per step</h2>
        <table className="tbl"><thead><tr><th>Step</th><th>Tier</th><th>Model</th><th className="num">Calls</th>
          <th className="num">Cached</th><th className="num">Tokens in / out</th><th className="num">$</th></tr></thead>
          <tbody>
            <tr><td>Screening, scoring, verdict rules, HTML/CSV parsing</td><td>0</td><td>no model (code)</td>
              <td className="num">–</td><td className="num">–</td><td className="num">0</td><td className="num">0</td></tr>
            {eff.steps.map((s, i) => (
              <tr key={i}><td>{STEP_LABEL[s.step] ?? s.step}</td><td>{s.tier}</td><td>{s.model}</td>
                <td className="num">{s.calls - (s.cached ?? 0)}</td><td className="num">{s.cached ?? 0}</td>
                <td className="num">{s.tokens_in.toLocaleString()} / {s.tokens_out.toLocaleString()}</td>
                <td className="num">{s.cost_usd.toFixed(4)}</td></tr>))}
          </tbody></table>
        <Tech on={tech}>app.llm_calls · ModelRouter picks the model per tier from config.yaml (llm.models) · JSON schema, temperature 0</Tech>
      </section>
      <section className="card" aria-labelledby="tpc">
        <h2 id="tpc">Tokens per case</h2>
        {people.length === 0 ? <p className="mut">No model calls for any case yet.</p> :
          <table className="tbl"><thead><tr><th>Person</th><th>Verdict</th><th className="num">Tokens</th><th className="num">$</th></tr></thead>
            <tbody>{people.slice(0, 12).map((p) => (
              <tr key={p.person_id} title={p.steps.map((s) => `${STEP_LABEL[s.step] ?? s.step}: ${s.model}, ${s.tokens.toLocaleString()} tokens`).join('\n')}>
                <td><a href={`#/case/${encodeURIComponent(p.person_id)}`}>{p.name}</a></td><td>{p.verdict}</td>
                <td className="num">{p.tokens.toLocaleString()}</td><td className="num">{p.cost_usd.toFixed(4)}</td></tr>))}
            </tbody></table>}
        <Tech on={tech}>per case = triage + judge + reasoning calls for the person + reading that case's documents</Tech>
      </section>
    </div>
  )
}

// ---------- Screening engines (DuckDB default, ClickHouse alongside) ----------

function EngineLine({ ds }: { ds: Dataset }) {
  const [m, , reload] = useAsync<ScreeningMetrics>(() => api.screeningMetrics(ds), [ds])
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  async function runCh() {
    setBusy(true); setErr('')
    try { await api.clickhouseScreen(ds); reload() } catch (e) { setErr(String((e as Error).message)) } finally { setBusy(false) }
  }
  const ch = m?.engines.clickhouse
  const duck = m?.engines.duckdb
  return (
    <div className="engines" aria-label="Screening speed">
      {duck && <span className="chip">{duck.headline}</span>}
      {ch
        ? <span className="chip" title={`load ${((ch.load_ms ?? 0) / 1000).toFixed(2)} s · total ${(ch.total_ms / 1000).toFixed(2)} s`}>
            {ch.headline} · parity {ch.parity_ok}/{ch.rules_ok} rules identical to DuckDB
          </span>
        : <span className="chip muted">ClickHouse not run yet</span>}
      <button className="btn small" disabled={busy} onClick={() => void runCh()}>{busy ? 'Running on ClickHouse…' : 'Run on ClickHouse (0 units)'}</button>
      {err && <span className="bad">{err}</span>}
    </div>
  )
}

// ---------- Overview ----------

function Overview({ sh }: { sh: Shared }) {
  const { ds, cases, drafts, eff, rules, draftBy, tech } = sh
  const [tab, setTab] = useState<'open' | 'cleared'>('open')
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')
  const [scr] = useAsync<Screening>(() => api.screening(ds), [ds, cases.length])
  const [plan, planErr, replan] = useAsync<Plan>(() => api.plan(ds), [ds, eff?.units])
  const next = plan?.suspects[0]
  const [nextPlan] = useAsync<Plan | null>(() => (next ? api.plan(ds, next.person_id) : Promise.resolve(null)), [ds, next?.person_id, eff?.units])

  const sent = drafts.filter((d) => d.status === 'submitted')
  const correct = sent.filter((d) => d.correct === true).length
  const wrong = sent.filter((d) => d.correct === false).length
  const culprits = sent.map((d) => Number((d.response ?? {}).culprits)).find((x) => Number.isFinite(x) && x > 0)
  const open = cases.filter((c) => c.verdict !== 'innocent')
  const cleared = cases.filter((c) => c.verdict === 'innocent')
  const shown = tab === 'open' ? open : cleared

  async function rerun() {
    setBusy('Re-running rules…'); setErr('')
    try { await api.rerun(ds); await sh.reload(); replan() } catch (e) { setErr(String((e as Error).message)) } finally { setBusy('') }
  }

  return (
    <>
      <div className="pagehead">
        <div>
          <h1>Who to look at next</h1>
          <p className="lede">
            {scr?.run ? `${scr.run.entries.toLocaleString()} ledger entries screened with ${rules.length} rules for 0 units. ` : 'Not screened yet. '}
            {cases.length} people ranked; {cleared.length} cleared.
          </p>
          <Tech on={tech} inline>Screening · DuckDB SQL rules (screening/rules_*.py) on free downloads · 0 units · 0 tokens</Tech>
          <EngineLine ds={ds} />
        </div>
        <button className="btn" disabled={!!busy} onClick={() => void rerun()}>{busy || 'Re-run rules (0 units)'}</button>
      </div>
      {err && <div className="banner bad">{err}</div>}

      <Tech on={tech}>Run totals · app.api_calls + app.llm_calls · accusation answers from POST /api/{ds}/accuse</Tech>
      <section aria-label="Run totals" className="stats">
        {ds === 'practice'
          ? <Stat label="People proven" value={correct} sub={culprits ? `of ${culprits}` : sent.length ? '' : 'none sent yet'} tone="good" />
          : <Stat label="Accusations standing" value={sent.length} sub="final gives no feedback" />}
        <Stat label="Wrong accusations" value={ds === 'practice' ? wrong : '—'} tone={wrong ? 'bad' : ''} />
        <Stat label="Documents bought (units)" value={eff?.units ?? '…'} sub={`/ ${eff?.budget ?? '…'} budget`}
          bar={eff ? (eff.units / Math.max(1, eff.budget)) * 100 : 0} />
        <Stat label="LLM tokens" value={(eff?.tokens ?? 0).toLocaleString()} sub={`· $${(eff?.cost_usd ?? 0).toFixed(2)}`} />
      </section>
      <ModelPanel sh={sh} />

      <div className="split">
        <section className="card main" aria-labelledby="sus">
          <div className="cardhead">
            <h2 id="sus">Suspects, ranked by evidence</h2>
            <div className="chips">
              <button className={`chipbtn ${tab === 'open' ? 'on' : ''}`} onClick={() => setTab('open')}>Open · {open.length}</button>
              <button className={`chipbtn ${tab === 'cleared' ? 'on' : ''}`} onClick={() => setTab('cleared')}>Cleared · {cleared.length}</button>
            </div>
          </div>
          <Tech on={tech}>Ranking · scoring/service.py, no model · rule hits by role × independent families · proof dots = judge.py code checks</Tech>
          <div className="scroll-x">
            <table className="tbl">
              <thead><tr><th>Person</th><th>Pattern</th><th className="num">At stake</th><th>Proof</th><th className="num">Units</th><th>Status</th></tr></thead>
              <tbody>
                {shown.map((c) => {
                  const d = draftBy[c.person_id]
                  return (
                    <tr key={c.person_id} className={c.verdict === 'knowing' ? 'hot' : ''}>
                      <td><a href={`#/case/${encodeURIComponent(c.person_id)}`} className="who">{c.name}</a><div className="mut sm">{c.title}</div></td>
                      <td className="pattern">{c.pattern}</td>
                      <td className="num">{money(c.at_stake)}</td>
                      <td><Dots checks={c.checks} /></td>
                      <td className="num">{c.units}</td>
                      <td><PillTag p={statusOf(c, d)} /></td>
                    </tr>
                  )
                })}
                {shown.length === 0 && <tr><td colSpan={6} className="mut">{tab === 'open' ? 'No open suspects. Run the pipeline for this dataset.' : 'Nobody cleared yet.'}</td></tr>}
              </tbody>
            </table>
          </div>
        </section>

        <aside className="side">
          <section className="card accent" aria-labelledby="next">
            <div className="eyebrow">Next best request</div>
            {next && nextPlan && nextPlan.units > 0 ? <>
              <h2 id="next">{nextPlan.units} document{nextPlan.units === 1 ? '' : 's'} for {next.name}</h2>
              {nextPlan.suspects[0]?.triage && <p className="mut sm"><b>Rules + model:</b> SQL {next.score.toFixed(2)} · {nextPlan.suspects[0].triage.model} {nextPlan.suspects[0].triage.priority}/10 · combined {nextPlan.suspects[0].triage.combined.toFixed(2)}<br />{nextPlan.suspects[0].triage.reason.slice(0, 180)}</p>}
              <ul className="plan">
                {nextPlan.suspects[0]?.entries.map((e) => (
                  <li key={e.entry_id}><button className="link mono" onClick={() => sh.open({ kind: 'entry', id: e.entry_id })}>{e.entry_id}</button>
                    <div className="mut sm">{e.why.slice(0, 2).join(' · ')}</div></li>
                ))}
              </ul>
              <dl className="kv"><dt>Cost</dt><dd>{nextPlan.units} unit{nextPlan.units === 1 ? '' : 's'}</dd>
                <dt>Budget after</dt><dd>{nextPlan.remaining_after} of {nextPlan.budget}</dd></dl>
              <SpendButton ds={ds} plan={nextPlan} onDone={async () => { await sh.reload(); replan() }} />
            </> : <>
              <h2 id="next">Nothing worth a unit</h2>
              <p className="mut">{planErr || (plan && plan.spent >= plan.budget
                ? `Budget used: ${plan.spent} of ${plan.budget} units.`
                : 'Every open suspect either has the deciding documents already or cannot be accused (fewer than 2 independent signals).')}</p>
            </>}
            <button className="btn ghost sm" onClick={async () => { await api.triage(ds); replan() }}>Ask the model before spending (0 units)</button>
            <Tech on={tech}>llm/triage.py: Gemini tier 2 reads only the SQL signals, votes 0–10; it can re-order or veto, never add people or entries</Tech>
            <Tech on={tech}>docs/service.py make_plan (value of information, ≥2-signal gate, budget cap) → pbc_client: POST /pbc, 1 ID per request, cache + Idempotency-Key, never the same ID twice</Tech>
          </section>

          <section className="card" aria-labelledby="clr">
            <h2 id="clr">Cleared · no accusation</h2>
            <p className="mut sm">Shown on purpose: innocent look-alikes and why the rules let them go.</p>
            <Tech on={tech}>Code checks · own reimbursement, delegation register, HR actions, passive roles · 0 tokens</Tech>
            <ul className="cleared">
              {cleared.slice(0, 6).map((c) => (
                <li key={c.person_id}><a href={`#/case/${encodeURIComponent(c.person_id)}`} className="who">{c.name}</a>
                  <div className="mut sm">{c.reasons[0] ?? 'documents contradict the signal'} · {c.units} unit{c.units === 1 ? '' : 's'}</div></li>
              ))}
              {open.filter((c) => c.verdict !== 'knowing' && c.reasons.some((r) => /reimbursement|delegation/.test(r))).slice(0, 4).map((c) => (
                <li key={`x-${c.person_id}`}><a href={`#/case/${encodeURIComponent(c.person_id)}`} className="who">{c.name}</a>
                  <div className="mut sm">{c.reasons.find((r) => /reimbursement|delegation/.test(r))}</div></li>
              ))}
              {cleared.length === 0 && <li className="mut">Nobody cleared yet.</li>}
            </ul>
          </section>
        </aside>
      </div>
    </>
  )
}

function SpendButton({ ds, plan, onDone }: { ds: Dataset; plan: Plan; onDone: () => Promise<void> }) {
  const [stage, setStage] = useState<'idle' | 'confirm' | 'busy'>('idle')
  const [err, setErr] = useState('')
  const [res, setRes] = useState('')
  useEffect(() => { setStage('idle'); setRes('') }, [plan.plan_id])
  const n = plan.units
  return (
    <div className="spend">
      {stage === 'idle' && <button className="btn primary wide" disabled={n === 0} onClick={() => setStage('confirm')}>Request {n} document{n === 1 ? '' : 's'}</button>}
      {stage !== 'idle' && <>
        <p className="warn">This spends <b>{n} metered unit{n === 1 ? '' : 's'}</b> on {ds}. Units cannot be refunded.</p>
        <div className="row">
          <button className="btn" disabled={stage === 'busy'} onClick={() => setStage('idle')}>Cancel</button>
          <button className="btn primary" disabled={stage === 'busy'} onClick={async () => {
            setStage('busy'); setErr('')
            try {
              const r = await api.executePlan(ds, plan.plan_id)
              setRes(`Requested ${String(r.requested ?? n)} entr${Number(r.requested) === 1 ? 'y' : 'ies'}, ${String(r.documents ?? 0)} documents received.`)
              await onDone()
            } catch (e) { setErr(String((e as Error).message)) } finally { setStage('idle') }
          }}>{stage === 'busy' ? 'Requesting…' : `Spend ${n} unit${n === 1 ? '' : 's'}`}</button>
        </div>
      </>}
      {res && <p className="good sm">{res} Re-run rules to update the verdicts.</p>}
      {err && <p className="bad sm">{err}</p>}
    </div>
  )
}

// ---------- Case ----------

const KIND_TITLE: Record<string, string> = {
  benefit: 'The money reached the person or a relative',
  self_control: 'The same person did two control steps',
  override: 'A control was overridden',
  alteration: 'The person changed a record',
  concealment: 'A duplicate was hidden by an altered number',
  keyed_account: 'The person typed in the bank account that was paid',
  correspondence: 'Messages about the entry',
  contradiction: 'A record contradicts the signal',
  explained: 'A documented action explains it',
  action: 'The person appears in the document',
}

function JudgeButton({ ds, personId, onDone }: { ds: Dataset; personId: string; onDone: () => void }) {
  const [busy, setBusy] = useState(false)
  const [res, setRes] = useState<JudgeOne | null>(null)
  const [err, setErr] = useState('')
  async function run() {
    setBusy(true); setErr('')
    try { setRes(await api.judgeOne(ds, personId)); onDone() } catch (e) { setErr(String((e as Error).message)) } finally { setBusy(false) }
  }
  return (
    <div className="judge">
      <button className="btn small" disabled={busy} onClick={() => void run()}>{busy ? 'Judging…' : 'Judge with rules + Gemini (0 units)'}</button>
      {err && <div className="bad">{err}</div>}
      {res && <p className="mut">Rules: {res.rules_verdict} · Gemini ({res.model || 'none'}, tier {res.model_tier}): {res.model_verdict ?? '–'} →
        final <b>{res.verdict}</b> ({res.confidence}) · {(res.tokens.tokens_in + res.tokens.tokens_out).toLocaleString()} tokens · ${res.tokens.cost_usd.toFixed(4)}</p>}
    </div>
  )
}

function CaseView({ sh, personId }: { sh: Shared; personId: string }) {
  const { ds, rules, draftBy, tech, eff } = sh
  const [c, err] = useAsync<CaseDetail>(() => api.case(ds, personId), [ds, personId, eff?.units, sh.cases])
  const [gap, , regap] = useAsync<Plan>(() => api.plan(ds, personId), [ds, personId, eff?.units])
  const [busy, setBusy] = useState('')
  const [aerr, setAerr] = useState('')
  if (err) return <div className="banner bad">{err}</div>
  if (!c) return <div className="mut">Loading…</div>

  const draft = draftBy[personId]
  const title = (id: string) => rules.find((r) => r.rule_id === id)?.title ?? id
  const docName = (id: string | null) => c.documents.find((d) => d.document_id === id)?.filename ?? id ?? ''
  const key = new Set(c.tier0.key_findings)
  const owned = c.signals.filter((s) => s.weight >= 0.5).sort((a, b) => b.contribution - a.contribution).slice(0, 3)
  const shownF: (Finding & { i: number; key: boolean })[] = c.findings.map((f, i) => ({ ...f, i, key: key.has(i) }))
    .filter((f) => f.key || (f.strength !== 'weak' && f.kind !== 'action'))
    .sort((a, b) => Number(b.key) - Number(a.key)).slice(0, 8)
  const missing = c.tier0.checks.filter((x) => !x.ok)
  const pill = statusOf({ verdict: c.verdict, checks: c.tier0.checks }, draft)
  let n = 0

  async function prepare() {
    setBusy('Preparing…'); setAerr('')
    try { if (!draft) await api.makeDraft(ds, personId); await sh.reload(); go(`/signoff/${encodeURIComponent(personId)}`) }
    catch (e) { setAerr(String((e as Error).message)) } finally { setBusy('') }
  }

  return (
    <>
      <a href="#/overview" className="back">← All suspects</a>
      <div className="pagehead">
        <div>
          <div className="titlerow"><h1>{c.name}</h1><PillTag p={pill} /></div>
          <p className="lede">{c.title}{c.department ? `, ${c.department}` : ''} · {c.person_id}{c.employee_no ? ` · emp ${c.employee_no}` : ''} · rank {c.rank} · confidence {Math.round(c.confidence * 100)}%</p>
        </div>
        <div className="row">
          {c.verdict === 'knowing'
            ? <button className="btn primary" disabled={!!busy} onClick={() => void prepare()}>{busy || (draft ? 'Open sign-off' : 'Prepare accusation')}</button>
            : <button className="btn" disabled title="The evidence bar is not complete: accusing is blocked">Prepare accusation</button>}
        </div>
      </div>
      {aerr && <div className="banner bad">{aerr}</div>}

      <div className="split">
        <section className="card main pad" aria-labelledby="trail">
          <h2 id="trail">Evidence trail</h2>
          <p className="mut">From the ledger line back to the source. Every step opens the entry or document it cites.</p>
          <Tech on={tech}>evidence.py · HTML/CSV parsed by code (0 tokens) · scans → {eff?.models?.tier1 ?? 'tier-1 model'} with a JSON schema · cached by document + checksum</Tech>
          <ol className="trail">
            {owned.map((s) => (
              <li key={`s-${s.rule_id}-${s.role}`}>
                <div className="num-dot">{++n}</div>
                <div>
                  <div className="st">Ledger: {title(s.rule_id)}</div>
                  <div className="tx">{s.explanation}</div>
                  <div className="chips">{s.entry_ids.slice(0, 4).map((e) => <EntryChip key={e} id={e} open={sh.open} />)}
                    {s.entry_ids.length > 4 && <span className="mut sm">+{s.entry_ids.length - 4} more</span>}</div>
                  <div className="mut sm">Free · ledger · role: {s.role.replaceAll('_', ' ')}</div>
                  <Tech on={tech} inline>SQL rule {s.rule_id} ({s.family})</Tech>
                </div>
              </li>
            ))}
            {shownF.map((f) => (
              <li key={`f-${f.i}`} className={f.key ? 'key' : ''}>
                <div className="num-dot">{++n}</div>
                <div>
                  <div className="st">{KIND_TITLE[f.kind] ?? f.kind} {f.key && <span className="tag">deciding</span>} <span className={`str ${f.strength}`}>{f.strength}</span></div>
                  {f.kind === 'correspondence' ? <blockquote>{f.text}</blockquote> : <div className="tx">{f.text}</div>}
                  <div className="chips">
                    {f.entry_id && <EntryChip id={f.entry_id} open={sh.open} />}
                    {f.document_id && <button className="link sm" onClick={() => sh.open({ kind: 'doc', id: f.document_id!, name: docName(f.document_id) })}>{docName(f.document_id)}</button>}
                  </div>
                </div>
              </li>
            ))}
            {missing.map((m) => (
              <li key={`m-${m.id}`} className="missing">
                <div className="num-dot dashed">{++n}</div>
                <div><div className="st">Missing: {m.label.toLowerCase()}</div>
                  <div className="tx">{m.required ? 'Required before accusing.' : 'Not required, but it would make the case stronger.'}</div></div>
              </li>
            ))}
          </ol>

          <h2 className="mt">Why the rules decided “{c.tier0.verdict}”</h2>
          <ul className="reasons">{c.tier0.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
          {c.model.output && <p className="mut sm">Model second opinion ({c.model.name}): {String(c.model.output.verdict)} · {String(c.model.output.confidence)}. A model can lower a verdict, never create evidence.</p>}

          <h2 className="mt">Others on these entries, and why they are not accused</h2>
          {c.cleared_nearby.length === 0 && c.also_involved.length === 0 && <p className="mut">Nobody else handled these entries.</p>}
          <ul className="cleared">
            {c.cleared_nearby.map((p) => <li key={p.person_id}><b>{p.name}</b> <span className="mut sm">{p.title}</span><div className="mut sm">{p.reason}</div></li>)}
            {c.also_involved.map((p) => <li key={`a-${p.person_id}`}><a href={`#/case/${encodeURIComponent(p.person_id)}`} className="who">{p.name}</a> <span className="mut sm">also a suspect{p.reason ? `: ${p.reason}` : ''}</span></li>)}
          </ul>
        </section>

        <aside className="side">
          <EvidenceBar checks={c.tier0.checks} tech={tech} />
          <section className="card accent" aria-labelledby="nx">
            <div className="eyebrow">Closes the gap</div>
            {gap && gap.units > 0 ? <>
              <h2 id="nx">{gap.units} more document{gap.units === 1 ? '' : 's'} for this case</h2>
              <ul className="plan">{gap.suspects[0]?.entries.map((e) => (
                <li key={e.entry_id}><button className="link mono" onClick={() => sh.open({ kind: 'entry', id: e.entry_id })}>{e.entry_id}</button>
                  <div className="mut sm">{e.why.slice(0, 2).join(' · ')}</div></li>
              ))}</ul>
              <SpendButton ds={ds} plan={gap} onDone={async () => { await sh.reload(); regap() }} />
            </> : <>
              <h2 id="nx">No request planned</h2>
              <p className="mut sm">{gap?.skipped.find((s) => s.person_id === personId)?.reason ?? 'The deciding documents are already held.'}</p>
            </>}
            <Tech on={tech}>make_plan(person) → POST /pbc on confirm · cache blocks repeats · documents downloaded free, SHA-256 checked</Tech>
          </section>
          <section className="card" aria-labelledby="cost">
            <h2 id="cost">What this case cost</h2>
            <dl className="kv">
              <dt>Units</dt><dd>{c.units}</dd>
              <dt>Documents read</dt><dd>{c.documents.length}</dd>
              <dt>LLM tokens</dt><dd>{(c.tokens.tokens_in + c.tokens.tokens_out).toLocaleString()} {c.tokens.calls === 0 ? '· parsed by code' : `· $${c.tokens.cost_usd.toFixed(4)}`}</dd>
            </dl>
            {c.tokens.steps.length > 0 &&
              <table className="tbl"><thead><tr><th>Step</th><th>Model</th><th className="num">Tokens</th></tr></thead>
                <tbody>{c.tokens.steps.map((s, i) => (
                  <tr key={i}><td>{STEP_LABEL[s.step] ?? s.step}</td><td>{s.model}</td>
                    <td className="num">{(s.tokens_in + s.tokens_out).toLocaleString()}</td></tr>))}</tbody></table>}
            <JudgeButton ds={ds} personId={personId} onDone={() => void sh.reload()} />
            <Tech on={tech}>app.llm_calls per case: step, model, tokens in/out, latency, $</Tech>
          </section>
        </aside>
      </div>
    </>
  )
}

function EvidenceBar({ checks, tech }: { checks: Check[]; tech: boolean }) {
  const blocked = checks.some((c) => c.required && !c.ok)
  return (
    <section className="card" aria-labelledby="bar">
      <h2 id="bar">Evidence bar</h2>
      <ul className="checks">
        {checks.map((c) => (
          <li key={c.id} className={c.ok ? 'ok' : c.required ? 'no' : 'opt'}>
            <span aria-hidden="true">{c.ok ? '✓' : c.required ? '✕' : '–'}</span>{c.label}{!c.required && <span className="mut sm"> (optional)</span>}
          </li>
        ))}
      </ul>
      <p className="mut sm">{blocked ? 'Accusing is blocked until every required line is ticked.' : 'Every required line is ticked.'} Wrong accusations count against us.</p>
      <Tech on={tech}>judge.py tier0_verdict · each tick is a code check; no model decides a tick</Tech>
    </section>
  )
}

// ---------- Sign-off ----------

function SignOffList({ sh }: { sh: Shared }) {
  const list = sh.drafts.filter((d) => d.status !== 'rejected')
  return (
    <>
      <div className="pagehead"><div><h1>Sign-off</h1><p className="lede">Drafted accusations. Nothing is sent without your signature.</p></div></div>
      <section className="card main">
        <table className="tbl">
          <thead><tr><th>Person</th><th>Entries</th><th>Documents</th><th>Confidence</th><th>Status</th></tr></thead>
          <tbody>
            {list.map((d) => (
              <tr key={d.draft_id}>
                <td><a className="who" href={`#/signoff/${encodeURIComponent(d.person_id)}`}>{d.name}</a></td>
                <td>{d.transaction_ids.length}</td><td>{d.document_ids.length}</td><td>{Math.round(d.confidence * 100)}%</td>
                <td><PillTag p={statusOf({ verdict: 'knowing' }, d)} /></td>
              </tr>
            ))}
            {list.length === 0 && <tr><td colSpan={5} className="mut">No drafts. Drafts are created only for cases whose evidence bar is complete.</td></tr>}
          </tbody>
        </table>
      </section>
    </>
  )
}

function SignOff({ sh, personId }: { sh: Shared; personId: string }) {
  const { ds, draftBy, tech } = sh
  const draft = draftBy[personId]
  const [c] = useAsync<CaseDetail>(() => api.case(ds, personId), [ds, personId])
  const [remote] = useAsync<Remote | null>(() => api.remote(ds).catch(() => null), [ds, draft?.status])
  const [read, setRead] = useState(false)
  const [typed, setTyped] = useState('')
  const [by, setBy] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  if (!draft) return (
    <>
      <a href={`#/case/${encodeURIComponent(personId)}`} className="back">← Back to the case</a>
      <div className="banner">No draft for this person. A draft is created from the case once its evidence bar is complete.</div>
    </>
  )
  if (!c) return <div className="mut">Loading…</div>

  const caseDocs = new Set(c.documents.map((d) => d.document_id))
  const caseEntries = new Set([...c.signals.flatMap((s) => s.entry_ids), ...c.benefit.flatMap((b) => b.entry_ids)])
  const already = (remote?.accusations ?? []).find((a) => a.name.toLowerCase() === draft.name.toLowerCase())
  const sentHere = draft.status === 'submitted'
  const checks: Check[] = [
    ...c.tier0.checks.filter((x) => x.required),
    { id: 'docs', label: 'Every cited document came from our PBC responses', ok: draft.document_ids.length > 0 && draft.document_ids.every((d) => caseDocs.has(d)), required: true },
    { id: 'entries', label: 'Every cited entry is in the case', ok: draft.transaction_ids.length > 0 && draft.transaction_ids.every((e) => caseEntries.has(e)), required: true },
    { id: 'name', label: 'Name and ID match the staff directory', ok: draft.name === c.name && (!c.employee_no || !draft.employee_id || draft.employee_id === c.employee_no), required: true },
    { id: 'dup', label: 'Not already accused on the server (this team)', ok: sentHere || !already, required: true },
  ]
  const failing = checks.filter((x) => !x.ok)
  const nameOk = typed.trim().toLowerCase() === draft.name.toLowerCase()
  const canSend = draft.status === 'draft' && failing.length === 0 && read && nameOk && by.trim().length >= 2 && !busy
  const resp = draft.response ?? {}

  async function send() {
    setBusy(true); setErr('')
    try {
      const r = await api.review(draft.draft_id)          // one-time approval token, dashboard origin only
      await api.approve(draft.draft_id, { approval_token: r.approval_token, typed_name: typed, approved_by: by })
      await sh.reload()
    } catch (e) { setErr(String((e as Error).message)) } finally { setBusy(false) }
  }

  return (
    <>
      <a href={`#/case/${encodeURIComponent(personId)}`} className="back">← Back to the case</a>
      <div className="pagehead"><div>
        <h1>{sentHere ? `Accusation sent: ${draft.name}` : `Sign-off: accuse ${draft.name}?`}</h1>
        <p className="lede">PaperTrail drafts the accusation. You decide. Nothing is sent without your signature.</p>
      </div></div>

      {failing.length > 0 && !sentHere && (
        <div className="alert" role="alert">
          <svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3 2 21h20L12 3z" /><path d="M12 10v5" /><path d="M12 18h.01" /></svg>
          <div><b>Blocked: {failing.length} check{failing.length === 1 ? '' : 's'} fail{failing.length === 1 ? 's' : ''}</b><div>{failing.map((f) => f.label).join(' · ')}</div></div>
        </div>
      )}
      {sentHere && (
        <div className={`alert ${draft.correct === true ? 'okay' : draft.correct === false ? '' : 'info'}`} role="status">
          <div><b>{draft.correct === true ? 'Correct' : draft.correct === false ? 'Wrong' : 'Sent: the final dataset gives no feedback'}</b>
            <div>{String(resp.message ?? '')} {resp.found != null ? `Found ${String(resp.found)} of ${String(resp.culprits)}; wrong so far ${String(resp.wrong)}.` : ''}</div></div>
        </div>
      )}

      <div className="split">
        <section className="card main pad" aria-labelledby="draft">
          <h2 id="draft">Draft accusation</h2>
          <dl className="kv wide">
            <dt>Name</dt><dd>{draft.name}</dd>
            <dt>Employee ID</dt><dd>{draft.employee_id ?? '—'} ({draft.person_id})</dd>
            <dt>Entries cited</dt><dd className="chips">{draft.transaction_ids.map((e) => <EntryChip key={e} id={e} open={sh.open} />)}</dd>
            <dt>Documents cited</dt><dd>{draft.document_ids.length} of 20 allowed · all from our PBC responses
              <div className="chips">{draft.document_ids.map((d) => (
                <button key={d} className="link sm" onClick={() => sh.open({ kind: 'doc', id: d, name: c.documents.find((x) => x.document_id === d)?.filename ?? d })}>
                  {c.documents.find((x) => x.document_id === d)?.filename ?? d}</button>))}</div></dd>
          </dl>
          <label className="lbl" htmlFor="reason">Reasoning the judges will read</label>
          <textarea id="reason" rows={9} readOnly value={draft.reasoning} />
          <div className="mut sm">{draft.reasoning.length.toLocaleString()} of 50–4,000 characters · written by {draft.reasoning_source}. To change it, reject this draft and re-draft from the case.</div>
          <Tech on={tech}>accuse/service.py · reasoning from a compact evidence packet (never raw files) · {modelsLine(sh)}</Tech>
        </section>

        <aside className="side">
          <section className="card" aria-labelledby="checks">
            <h2 id="checks">Checks before sending</h2>
            <ul className="checks">{checks.map((x) => <li key={x.id} className={x.ok ? 'ok' : 'no'}><span aria-hidden="true">{x.ok ? '✓' : '✕'}</span>{x.label}</li>)}</ul>
            <Tech on={tech}>Code checks · documents vs our PBC cache · names vs staff directory · server list via GET /api/{ds}/accuse</Tech>
          </section>
          {!sentHere && draft.status === 'draft' && (
            <section className="card" aria-labelledby="sign">
              <h2 id="sign">Your signature</h2>
              <label className="check"><input type="checkbox" checked={read} disabled={failing.length > 0} onChange={(e) => setRead(e.target.checked)} /> I have read the cited documents and stand behind this accusation.</label>
              <label className="lbl">Type the person's full name<input value={typed} disabled={failing.length > 0} onChange={(e) => setTyped(e.target.value)} placeholder={draft.name} /></label>
              <label className="lbl">Approved by<input value={by} disabled={failing.length > 0} onChange={(e) => setBy(e.target.value)} placeholder="your name" /></label>
              <button className="btn danger wide" disabled={!canSend} onClick={() => void send()}>{busy ? 'Sending…' : 'Sign and send'}</button>
              <div className="row mt-s">
                <button className="btn sm" disabled={busy} onClick={async () => { await api.reject(draft.draft_id, by || 'reviewer'); await sh.reload() }}>Reject draft</button>
              </div>
              <p className="mut sm">{ds === 'practice' ? 'Wrong accusations count against us and cannot be undone in practice.' : 'On final an accusation stands until withdrawn; a wrong one counts against us.'}</p>
              {err && <p className="bad sm">{err}</p>}
              <Tech on={tech}>Human click only → POST /api/{ds}/accuse · one-time token + typed name + dashboard origin · no code path sends without it</Tech>
            </section>
          )}
          {sentHere && ds === 'final' && (
            <section className="card"><h2>Withdraw</h2>
              <button className="btn" onClick={async () => { await api.withdraw(draft.draft_id); await sh.reload() }}>Withdraw this accusation</button></section>
          )}
        </aside>
      </div>
    </>
  )
}
const modelsLine = (sh: Shared) => `models: ${Object.entries(sh.eff?.models ?? {}).map(([k, v]) => `${k} ${v}`).join(', ') || 'none'}`

// ---------- Run log ----------

function AuditCard({ sh }: { sh: Shared }) {
  const [a] = useAsync<{ types: AuditType[] }>(() => api.extractAudit(sh.ds), [sh.ds, sh.eff?.units])
  if (!a || a.types.length === 0) return null
  const weak = a.types.filter((t) => t.spot_agreement != null && t.spot_agreement < 0.8)
  return (
    <section className="card main">
      <div className="cardhead"><h2>Did the code read every document correctly?</h2></div>
      <p className="mut sm">Coverage = share of each document's text (letterhead excluded) captured as fields or tables. One document per type,
        the worst-covered, is re-read by the small model and compared. {weak.length === 0 ? 'Every type agrees.' : `${weak.length} type(s) had gaps: their documents were filled by the model (code values always win).`}</p>
      <Tech on={sh.tech}>llm/extract_audit.py · coverage is free · spot check tier 1 · model-filled fields are marked on the document</Tech>
      <div className="scroll-x"><table className="tbl small">
        <thead><tr><th>Document type</th><th className="num">Docs</th><th className="num">Lowest coverage</th><th className="num">Spot check</th><th className="num">Filled</th><th>Fields added by model</th></tr></thead>
        <tbody>{a.types.map((t) => (
          <tr key={t.doc_type}><td className="mono">{t.doc_type}</td><td className="num">{t.documents}</td>
            <td className="num">{t.min_coverage == null ? '' : `${Math.round(t.min_coverage * 100)}%`}</td>
            <td className="num">{t.spot_agreement == null ? (t.flagged ? 'flagged' : '–') : <span className={`pill ${t.spot_agreement >= 0.8 ? 'ok' : 'need'}`}>{Math.round(t.spot_agreement * 100)}%</span>}</td>
            <td className="num">{t.filled || ''}</td><td className="mut sm">{t.fields_added.join(', ')}</td></tr>))}</tbody>
      </table></div>
    </section>
  )
}

function RunLogView({ sh }: { sh: Shared }) {
  const [log, err] = useAsync<RunLog>(() => api.runlog(sh.ds), [sh.ds, sh.eff?.units, sh.drafts.length])
  if (err) return <div className="banner bad">{err}</div>
  if (!log) return <div className="mut">Loading…</div>
  const units = log.by_endpoint.reduce((a, g) => a + g.units, 0)
  const calls = log.by_endpoint.reduce((a, g) => a + g.calls, 0)
  return (
    <>
      <div className="pagehead"><div><h1>Run log</h1>
        <p className="lede">Every external call PaperTrail made on {sh.ds}: {calls.toLocaleString()} calls, {units} metered units, {(log.tokens.tokens_in + log.tokens.tokens_out).toLocaleString()} LLM tokens.</p></div></div>
      <Tech on={sh.tech}>app.api_calls (endpoint, IDs, units, status) + app.llm_calls (step, model, tokens, $) · written by every client call</Tech>
      <section className="card main">
        <div className="cardhead"><h2>Challenge API calls by endpoint</h2></div>
        <table className="tbl">
          <thead><tr><th>Method</th><th>Endpoint</th><th>Status</th><th className="num">Calls</th><th className="num">Units</th><th>Last</th></tr></thead>
          <tbody>{log.by_endpoint.map((g, i) => (
            <tr key={i}><td className="mono">{g.method}</td><td className="mono">{g.endpoint}</td><td><span className={`pill ${g.status < 300 ? 'ok' : g.status < 500 ? 'need' : 'wrong'}`}>{g.status}</span></td>
              <td className="num">{g.calls}</td><td className="num">{g.units}</td><td className="mut sm">{g.last.slice(0, 19)}</td></tr>))}
            {log.by_endpoint.length === 0 && <tr><td colSpan={6} className="mut">No calls yet.</td></tr>}
          </tbody>
        </table>
      </section>
      <section className="card main">
        <div className="cardhead"><h2>Model use per step</h2></div>
        <table className="tbl">
          <thead><tr><th>Step</th><th>Tier</th><th>Model</th><th className="num">Calls</th><th className="num">Tokens in / out</th><th className="num">$</th></tr></thead>
          <tbody>{log.tokens.steps.map((s, i) => (
            <tr key={i}><td>{s.step}</td><td>{s.tier}</td><td className="mono">{s.model}</td><td className="num">{s.calls}</td>
              <td className="num">{s.tokens_in.toLocaleString()} / {s.tokens_out.toLocaleString()}</td><td className="num">{s.cost_usd.toFixed(4)}</td></tr>))}
            {log.tokens.steps.length === 0 && <tr><td colSpan={6} className="mut">No model calls: everything ran as code (tier 0).</td></tr>}
          </tbody>
        </table>
      </section>
      <AuditCard sh={sh} />
      <section className="card main">
        <div className="cardhead"><h2>Latest calls</h2></div>
        <div className="scroll-x"><table className="tbl small">
          <thead><tr><th>Time</th><th>Call</th><th>Status</th><th className="num">IDs</th><th className="num">Units</th><th className="num">ms</th></tr></thead>
          <tbody>{log.recent.map((r, i) => (
            <tr key={i}><td className="mut sm">{r.ts.slice(0, 19)}</td><td className="mono">{r.method} {r.endpoint}</td><td>{r.status}</td>
              <td className="num">{r.ids}</td><td className="num">{r.units}</td><td className="num">{r.duration_ms}</td></tr>))}</tbody>
        </table></div>
      </section>
    </>
  )
}

// ---------- shared viewers ----------

function EntryChip({ id, open }: { id: string; open: (v: Viewer) => void }) {
  return <button className="chip mono" onClick={() => open({ kind: 'entry', id })}>{id}</button>
}

function AuthBox() {
  const [st, setSt] = useState<Awaited<ReturnType<typeof api.authStatus>> | null>(null)
  useEffect(() => { api.authStatus().then(setSt).catch(() => setSt(null)) }, [])
  if (!st) return null
  if (!st.enabled) return <span className="auth off" title={st.warning ?? ''}>2FA off</span>
  return <span className="auth">{st.user} · 2FA <button className="link light" onClick={() => api.logout().then(() => location.reload())}>log out</button></span>
}

// Login gate: with auth on, nothing renders (and every API route answers 401) until password + SMS code pass.
function Login({ onDone }: { onDone: () => void }) {
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const [rid, setRid] = useState('')
  const [code, setCode] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  async function go(f: () => Promise<unknown>) {
    setBusy(true); setErr('')
    try { await f() } catch (e) { setErr(String((e as Error).message)) } finally { setBusy(false) }
  }
  return (
    <main className="login-page">
      <form className="card login-card" onSubmit={(e) => {
        e.preventDefault()
        void go(async () => {
          if (!rid) {
            const r = await api.authStart(name, password); setPassword('')
            if (r.user) onDone()            // DEV: SMS step skipped
            else if (r.request_id) setRid(r.request_id)
          }
          else { await api.authCheck(rid, code); onDone() }
        })
      }}>
        <h1>PaperTrail</h1>
        <p className="mut">Auditor sign-in · password, then a one-time code by SMS (Vonage Verify)</p>
        {!rid ? <>
          <label>Name<input autoComplete="username" value={name} onChange={(e) => setName(e.target.value)} required /></label>
          <label>Password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
          <button className="btn" disabled={busy}>{busy ? 'Checking…' : 'Continue'}</button>
        </> : <>
          <label>Code from SMS<input inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{4,10}" value={code}
            onChange={(e) => setCode(e.target.value)} required autoFocus /></label>
          <button className="btn" disabled={busy}>{busy ? 'Verifying…' : 'Verify'}</button>
          <button type="button" className="link" onClick={() => { setRid(''); setCode('') }}>Start again</button>
        </>}
        {err && <div className="banner bad">{err}</div>}
      </form>
    </main>
  )
}

export default function Root() {
  const [st, setSt] = useState<{ enabled: boolean; user: string | null } | null | 'down'>(null)
  const refresh = useCallback(() => { api.authStatus().then(setSt).catch(() => setSt('down')) }, [])
  useEffect(refresh, [refresh])
  if (st === null) return null
  if (st !== 'down' && st.enabled && !st.user) return <Login onDone={refresh} />
  return <App />
}

function Drawer({ ds, v, onClose, open }: { ds: Dataset; v: NonNullable<Viewer>; onClose: () => void; open: (v: Viewer) => void }) {
  const [entry, setEntry] = useState<LedgerEntry | null>(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    setEntry(null); setErr('')
    if (v.kind === 'entry') api.entry(ds, v.id).then(setEntry).catch((e) => setErr(String(e.message)))
  }, [ds, v])
  return (
    <div className="drawer" role="dialog" aria-label={v.kind === 'entry' ? `Ledger entry ${v.id}` : v.name}>
      <div className="dhead">
        <b>{v.kind === 'entry' ? `Ledger entry ${v.id}` : v.name}</b>
        {v.kind === 'doc' && <a href={api.docUrl(ds, v.id)} target="_blank" rel="noreferrer">open</a>}
        <button className="x" onClick={onClose} aria-label="Close">×</button>
      </div>
      {err && <div className="banner bad">{err}</div>}
      {v.kind === 'doc' && (/\.html?$/i.test(v.name)
        ? <iframe title={v.name} src={api.docUrl(ds, v.id)} sandbox="" className="preview" />
        : /\.(png|jpe?g|gif|webp)$/i.test(v.name)
          ? <div className="preview img"><img src={api.docUrl(ds, v.id)} alt={v.name} /></div>
          : <iframe title={v.name} src={api.docUrl(ds, v.id)} className="preview" />)}
      {v.kind === 'entry' && entry && (
        <div className="entry">
          <div className="mut sm">Source: {entry.source.file}, rows {entry.source.rows.join(', ')}</div>
          <dl className="kv">
            {['entry_date', 'source', 'doc_ref', 'memo', 'preparer_name', 'approver_name', 'amount', 'counterparty'].map((k) =>
              entry.entry[k] != null && <div key={k} className="kvrow"><dt>{k.replace('_', ' ')}</dt><dd>{String(entry.entry[k])}</dd></div>)}
          </dl>
          <div className="scroll-x">
            <table className="tbl small">
              <thead><tr>{Object.keys(entry.lines[0] ?? {}).map((k) => <th key={k}>{k}</th>)}</tr></thead>
              <tbody>{entry.lines.map((l, i) => <tr key={i}>{Object.values(l).map((x, j) => <td key={j}>{x == null ? '' : String(x)}</td>)}</tr>)}</tbody>
            </table>
          </div>
          <h3>Documents for this entry</h3>
          {entry.documents.length === 0 && <div className="mut sm">None requested (no metered units spent on this entry).</div>}
          <div className="chips">{entry.documents.map((d) => (
            <button key={d.document_id} className="link sm" onClick={() => open({ kind: 'doc', id: d.document_id, name: d.filename })}>
              {d.filename}{d.verified ? '' : ' (unverified)'}
            </button>
          ))}</div>
        </div>
      )}
    </div>
  )
}
