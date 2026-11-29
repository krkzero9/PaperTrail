import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { api, money } from './api'
import type { AuditType, CaseBrief, CaseDetail, Check, Dataset, Draft, Efficiency, Finding, LedgerEntry, Plan, Remote, Rule, JudgeOne, RunLog, Screening, ScreeningMetrics, TeamView, Job, JobLine, RulesetView } from './api'
import './App.css'

// PaperTrail auditor UI: Overview -> Case (evidence trail) -> Sign-off. Every number comes from the backend.
// Hash routes: #/overview  #/case/<person_id>  #/signoff/<person_id>  #/runlog

type Route = { view: 'overview' } | { view: 'case'; id: string } | { view: 'signoff'; id?: string } | { view: 'runlog' } | { view: 'cases' }
type Viewer = { kind: 'entry'; id: string } | { kind: 'doc'; id: string; name: string } | null

function parseHash(): Route {
  const [, view, id] = window.location.hash.replace(/^#/, '').split('/')
  if (view === 'case' && id) return { view: 'case', id: decodeURIComponent(id) }
  if (view === 'signoff') return { view: 'signoff', id: id ? decodeURIComponent(id) : undefined }
  if (view === 'runlog') return { view: 'runlog' }
  if (view === 'cases') return { view: 'cases' }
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

  const [loading, setLoading] = useState(true)
  const [booted, setBooted] = useState(false)
  const reload = useCallback(async () => {
    setError(''); setLoading(true)
    try {
      const [c, d, e] = await Promise.all([api.cases(ds), api.drafts(ds), api.efficiency(ds)])
      setCases(c); setDrafts(d); setEff(e)
    } catch (err) { setError(String((err as Error).message)) } finally { setLoading(false); setBooted(true) }
  }, [ds])
  useEffect(() => { void reload() }, [reload])

  const draftBy = useMemo(() => {
    const m: Record<string, Draft> = {}
    const rank = (st: string) => ({ draft: 0, submitted: 1, error: 2, sending: 2 } as Record<string, number>)[st] ?? 9
    for (const d of drafts) if (!m[d.person_id] || rank(d.status) < rank(m[d.person_id].status)) m[d.person_id] = d
    return m
  }, [drafts])

  const sh: Shared = { ds, cases, drafts, eff, rules, draftBy, reload, tech, open: setViewer }
  const caseId = route.view === 'case' ? route.id : route.view === 'signoff' ? route.id : undefined
  const nav = (label: string, path: string, active: boolean) =>
    <a href={`#${path}`} className={active ? 'on' : ''} aria-current={active ? 'page' : undefined}>{label}</a>

  if (!booted) return <Boot />
  return (
    <div className="app">
      <header className="top">
        <div className="brand">
          <span className="brand-mark"><Logo /></span>
          <span className="logo">PaperTrail</span>
          <span className="ctx">Cortea Audit Quality Agent</span>
        </div>
        <nav aria-label="Main">
          {nav('Overview', '/overview', route.view === 'overview')}
          {nav('Cases', '/cases', route.view === 'case' || route.view === 'cases')}
          {nav('Sign-off', caseId ? `/signoff/${encodeURIComponent(caseId)}` : '/signoff', route.view === 'signoff')}
          {nav('Pipeline', '/runlog', route.view === 'runlog')}
        </nav>
        <div className="tools">
          <div className="seg" role="group" aria-label="Dataset">
            {(['practice', 'final'] as Dataset[]).map((d) => (
              <button key={d} className={d === ds ? 'on' : ''} onClick={() => { setDs(d); go('/overview') }}>{d}</button>
            ))}
          </div>
          <label className="techtoggle"><input type="checkbox" checked={tech} onChange={(e) => setTech(e.target.checked)} /> Show tech</label>
          <AuthBox />
          <button className={`icon-btn ${loading ? 'spin' : ''}`} aria-label="Reload data" disabled={loading} onClick={() => void reload()}>
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M20 11a8 8 0 1 0-2.3 5.6M20 5v6h-6" /></svg>
          </button>
        </div>
      </header>
      {error && <div className="banner bad">{error}</div>}
      <main className="page view-enter" key={`${ds}-${route.view}`}>
        {route.view === 'overview' && <Overview sh={sh} />}
        {route.view === 'cases' && <CasesList sh={sh} />}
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

/* PaperTrail mark: a sheet with a folded corner and a trail of entries leading to the finding (green). */
const Logo = ({ size = 22 }: { size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden="true">
    <path d="M6.5 2.75h7.25l4.75 4.75v12.25a1.5 1.5 0 0 1-1.5 1.5H6.5A1.5 1.5 0 0 1 5 19.75V4.25a1.5 1.5 0 0 1 1.5-1.5Z"
      stroke="#fff" strokeWidth="1.6" strokeLinejoin="round" />
    <path d="M13.75 2.75V7.5h4.75" stroke="#fff" strokeWidth="1.6" strokeLinejoin="round" />
    <path d="M8.25 17.25 11.25 14.25 14.5 12.25" stroke="#fff" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    <circle cx="8.25" cy="17.25" r="1.5" fill="#fff" />
    <circle cx="11.25" cy="14.25" r="1.5" fill="#fff" />
    <circle cx="14.5" cy="12.25" r="2" fill="#22c97a" />
  </svg>
)

function Boot() {
  return (
    <div className="boot"><div className="boot-inner">
      <div className="brand"><span className="brand-mark"><Logo /></span><span className="logo">PaperTrail</span></div>
      <p className="mut" style={{ marginTop: 18 }}>Opening the books: ledger screens, request plan and case files.</p>
      <div className="bar"><div /></div>
    </div></div>
  )
}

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
    <div className="pair">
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
                <td className="nowrap"><a href={`#/case/${encodeURIComponent(p.person_id)}`}>{p.name}</a></td><td>{p.verdict}</td>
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
            {ch.headline} · {ch.parity_ok} of {ch.rules_ok} rules give hits identical to DuckDB
          </span>
        : <span className="chip muted">ClickHouse not run yet</span>}
      <button className="btn small" disabled={busy} onClick={() => void runCh()}>{busy ? 'Running on ClickHouse…' : 'Run on ClickHouse (costs 0 units)'}</button>
      {err && <span className="bad">{err}</span>}
    </div>
  )
}

// ---------- Overview board (team design: leads radar, strongest case, Gemini rings, verdicts, next action) ----------

function Ring({ value, label, size = 108 }: { value: number; label: string; size?: number }) {
  const sw = size * 0.083, r = size / 2 - size * 0.13, c = 2 * Math.PI * r
  const v = Math.max(0, Math.min(1, value || 0))
  return (
    <div className="ring" style={{ width: size, height: size }} role="img" aria-label={`${label}: ${Math.round(v * 100)}%`}>
      <svg width={size} height={size}>
        <circle cx={size / 2} cy={size / 2} r={size / 2 - 2} fill="none" stroke="var(--hair)" strokeWidth={sw * 0.55} strokeDasharray="1 5" />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--sunken)" strokeWidth={sw} />
        <circle className="ring-arc" cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--green)" strokeWidth={sw} strokeLinecap="round"
          transform={`rotate(-90 ${size / 2} ${size / 2})`} strokeDasharray={c} strokeDashoffset={c * (1 - v)} />
      </svg>
      <b>{Math.round(v * 100)}%</b>
    </div>
  )
}

const shortRule = (t: string) => { const w = t.replace(/^(Unusual share of|Entry|Payment|Manual)\s+/i, '').split(/\s+/).slice(0, 2).join(' '); return w.length > 16 ? `${w.slice(0, 15)}…` : w }

function Radar({ axes, size = 250 }: { axes: { label: string; value: number }[]; size?: number }) {
  const n = Math.max(3, axes.length), cx = size / 2, cy = size / 2, R = size / 2 - 30, W = size + 150
  const max = Math.max(1, ...axes.map((a) => a.value))
  const pt = (i: number, f: number) => [cx + R * f * Math.sin((2 * Math.PI * i) / n), cy - R * f * Math.cos((2 * Math.PI * i) / n)]
  const f = (v: number) => 0.08 + 0.92 * Math.sqrt(v / max)          // square root: one huge rule does not flatten the rest
  return (
    <svg width={W} height={size} viewBox={`${-75} 0 ${W} ${size}`} style={{ maxWidth: '100%' }} className="radar" role="img" aria-label={`Hits by rule: ${axes.map((a) => `${a.label} ${a.value}`).join(', ')}`}>
      {[0.25, 0.5, 0.75, 1].map((k) => <polygon key={k} points={axes.map((_, i) => pt(i, k).join(',')).join(' ')} fill="none" stroke="var(--hair)" />)}
      {axes.map((_, i) => <line key={i} x1={cx} y1={cy} x2={pt(i, 1)[0]} y2={pt(i, 1)[1]} stroke="var(--hair)" />)}
      <polygon points={axes.map((a, i) => pt(i, f(a.value)).join(',')).join(' ')} fill="rgba(19,138,82,.16)" stroke="var(--green)" strokeWidth="2" strokeLinejoin="round" />
      {axes.map((a, i) => {
        const [x, y] = pt(i, f(a.value)), [lx, ly] = pt(i, 1.13)
        return <g key={i}><circle cx={x} cy={y} r="4.5" fill="var(--green)" stroke="#fff" strokeWidth="2"><title>{a.label}: {a.value} hits</title></circle>
          <text x={lx} y={ly} textAnchor={Math.abs(lx - cx) < 12 ? 'middle' : lx > cx ? 'start' : 'end'} dominantBaseline="middle" fontSize="10.5" fill="var(--muted)">{i + 1} {shortRule(a.label)}</text></g>
      })}
    </svg>
  )
}

type ScreenSummary = { by_rule: { rule_id: string; title: string; severity: string; matching_hits: number; status: string }[] }

function OverviewBoard({ sh, correct, wrong, culprits, sent, next }: {
  sh: Shared; correct: number; wrong: number; culprits?: number; sent: number; next: { name: string; units: number } | null
}) {
  const { ds, cases, eff, draftBy } = sh
  const [sum] = useAsync<ScreenSummary>(() => fetch(`/screening/${ds}?hits_per_rule=1`, { headers: { 'X-PaperTrail-UI': '1' } })
    .then((r) => { if (!r.ok) throw new Error(String(r.status)); return r.json() }), [ds, cases.length])
  const proven = cases.filter((c) => c.verdict === 'knowing').sort((a, b) => (b.at_stake ?? 0) - (a.at_stake ?? 0))
  const lead = proven[0]
  const [detail] = useAsync<CaseDetail | null>(() => (lead ? api.case(ds, lead.person_id) : Promise.resolve(null)), [ds, lead?.person_id])
  const axes = (sum?.by_rule ?? []).filter((r) => r.status === 'ok' && r.matching_hits > 0)
    .sort((a, b) => b.matching_hits - a.matching_hits).slice(0, 7).map((r) => ({ label: r.title, value: r.matching_hits, sev: r.severity }))
  const open = cases.filter((c) => c.verdict === 'unclear').length, cleared = cases.filter((c) => c.verdict === 'innocent').length
  const total = Math.max(1, proven.length + open + cleared)
  const steps = eff?.steps ?? []
  const calls = steps.reduce((a, x) => a + x.calls, 0)
  const small = steps.filter((x) => x.tier <= 2).reduce((a, x) => a + x.calls, 0)
  const cached = steps.reduce((a, x) => a + (x.cached ?? 0), 0)
  const codeOnly = cases.filter((c) => c.model_tier === 0).length
  const accusedIds = new Set(sh.drafts.filter((d) => d.status === 'submitted').map((d) => d.person_id))
  const filedProven = proven.filter((c) => accusedIds.has(c.person_id)).length
  const leadDraft = lead && draftBy[lead.person_id]
  const leadEntries = leadDraft ? leadDraft.transaction_ids.length
    : detail ? new Set([...detail.signals.flatMap((x) => x.entry_ids), ...detail.benefit.flatMap((x) => x.entry_ids)]).size : 0
  const leadDocs = leadDraft ? leadDraft.document_ids.length : detail?.documents.length ?? 0
  const unsent = proven.filter((c) => !accusedIds.has(c.person_id)).length
  const action = next ? { h: `Request ${next.units} document${next.units === 1 ? '' : 's'} for ${next.name}`, sub: 'Best value for one unit right now', href: '#/overview', btn: 'See the request', scroll: true }
    : unsent ? { h: 'Review the proven cases', sub: `${unsent} proven, not yet signed`, href: '#/signoff', btn: 'Open the drafts', scroll: false }
    : { h: 'Look at the open leads', sub: `${open} cases still open`, href: '#/cases', btn: 'Open cases', scroll: false }
  const node = (k: string, v: ReactNode, sub: string) => (
    <div className="node" key={k}><span className="mut">{k}</span><b className={String(v).length > 18 ? 'long' : ''}>{v}</b><span className="mut sm">{sub}</span></div>)

  return (
    <div className="ov">
      <section className="card cov" aria-labelledby="cov">
        <h2 id="cov">Where the leads are</h2>
        {axes.length >= 3 ? <Radar axes={axes} /> : <p className="mut">Screen the ledger to see where the hits are.</p>}
        <ol className="cov-list">
          {axes.map((a, i) => (
            <li key={a.label}><span className="mut">{i + 1}</span><span>{a.label}</span>
              <span className={`pill ${a.sev === 'H' ? 'wrong' : a.sev === 'M' ? 'need' : 'weak'}`}>{a.value.toLocaleString()} hits</span></li>))}
        </ol>
      </section>

      <section className="card hero" aria-labelledby="hero">
        <div className="cardhead flush"><h2 id="hero">Strongest case</h2>{lead && <span className="pill ready">◆ Proven</span>}</div>
        <div className="hero-body">
          <div className="chain-stage">
            {lead ? <>
              <h3><a href={`#/case/${encodeURIComponent(lead.person_id)}`}>{lead.name}</a></h3>
              <div className="chain">
                {node('Person', lead.name, lead.title)}
                {node('What they did', lead.pattern.replace(`${lead.name} (${lead.person_id}) `, '').slice(0, 80), `${lead.independent_signals} independent signals`)}
                {node('Ledger entries', leadEntries, 'cited in the case')}
                {node('Documents', leadDocs, 'each one received from the client')}
                {node('At stake', lead.at_stake != null ? `USD ${money(lead.at_stake)}` : '–', 'on the strongest pattern')}
              </div>
            </> : <div className="mut">No proven case yet. Request documents for the top suspects, then judge the cases.</div>}
          </div>
          <div className="hero-stats">
            <div className="hstat"><div><div className="mut">Units used</div><span className="pill ok">{eff?.units ?? 0} of {eff?.budget ?? 0}</span></div>
              <span className="big">{eff ? Math.round((100 * eff.units) / Math.max(1, eff.budget)) : 0}%</span></div>
            <div className="hstat"><div><div className="mut">Model spend</div><span className="pill weak">{(eff?.tokens ?? 0).toLocaleString()} tokens</span></div>
              <span className="big">${(eff?.cost_usd ?? 0).toFixed(2)}</span></div>
            <div className="hstat"><div><div className="mut">{ds === 'practice' ? 'Accusations confirmed correct' : 'Accusations filed'}</div>
              <span className={`pill ${wrong ? 'wrong' : 'ok'}`}>{ds === 'practice' ? `${culprits ? `of ${culprits} culprits` : 'by the challenge'} · ${wrong} wrong` : 'no feedback on final'}</span></div>
              <span className="big">{ds === 'practice' ? correct : sent}</span></div>
          </div>
        </div>
      </section>

      <section className="card gem" aria-labelledby="gem">
        <h2 id="gem">Gemini at work</h2>
        <div className="rings">
          {([['Calls on the small models', small, calls], ['Reads answered from cache', cached, calls + cached], ['Cases decided by code alone', codeOnly, cases.length]] as const).map(([label, a, b]) => (
            <div key={label}><Ring value={b ? a / b : 0} label={label} /><div className="ring-label">{label}</div><div className="mut sm">{a.toLocaleString()} of {b.toLocaleString()}</div></div>))}
        </div>
        <p className="mut sm">Tier 0 is code. Gemini reads scans, votes before units are spent and gives a second opinion; it can lower a verdict, never create evidence.</p>
      </section>

      <section className="card verd" aria-labelledby="verd">
        <h2 id="verd">Case verdicts</h2>
        <div className="verd-head">
          {([['Proven', proven.length], ['Open', open], ['Cleared', cleared]] as const).map(([k, v]) => (
            <div key={k}><div className="mut">{k}</div><span className="big">{Math.round((100 * v) / total)}%</span><div className="mut sm">{v} people</div></div>))}
        </div>
        <div className="stack" role="img" aria-label={`Proven ${proven.length}, open ${open}, cleared ${cleared}`}>
          {([[proven.length, 'var(--ink)'], [open, 'var(--orange)'], [cleared, 'var(--hatch)']] as const).map(([v, bg], i) => v > 0 &&
            <div key={i} style={{ background: bg, flexGrow: v }} />)}
        </div>
        <p className="mut sm">{filedProven} of {proven.length} proven cases filed so far. A proven case still needs a person's signature before it is sent.</p>
      </section>

      <div className="next next-card">
        <h3>{action.h}</h3>
        <div><div className="next-sub">{action.sub}</div>
          <a className="btn" href={action.href} onClick={action.scroll ? (e) => { e.preventDefault(); document.getElementById('next')?.scrollIntoView({ behavior: 'smooth' }) } : undefined}>{action.btn}</a></div>
      </div>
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
            {scr?.run ? `${scr.run.entries.toLocaleString()} ledger entries screened with ${rules.length} rules; screening costs 0 units. ` : 'Not screened yet. '}
            {cases.length} people ranked; {cleared.length} cleared.
          </p>
          <Tech on={tech} inline>Screening · DuckDB SQL rules (screening/rules_*.py) on free downloads · 0 units · 0 tokens</Tech>
          <EngineLine ds={ds} />
        </div>
        <button className="btn" disabled={!!busy} onClick={() => void rerun()}>{busy || 'Re-run rules (costs 0 units)'}</button>
      </div>
      {err && <div className="banner bad">{err}</div>}

      <Tech on={tech}>Run totals · app.api_calls + app.llm_calls · accusation answers from POST /api/{ds}/accuse</Tech>
      <OverviewBoard sh={sh} correct={correct} wrong={wrong} culprits={culprits} sent={sent.length}
        next={next && nextPlan && nextPlan.units > 0 ? { name: next.name, units: nextPlan.units } : null} />
      <div className="split">
        <section className="card main" aria-labelledby="sus">
          <div className="cardhead">
            <h2 id="sus">Suspects, ranked by evidence</h2>
            <div className="chips">
              <button className={`chipbtn ${tab === 'open' ? 'on' : ''}`} onClick={() => setTab('open')}>Proven + open · {open.length}</button>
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
            <button className="btn ghost sm" onClick={async () => { await api.triage(ds); replan() }}>Ask the model before spending (costs 0 units)</button>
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
                <li key={`x-${c.person_id}`}><a href={`#/case/${encodeURIComponent(c.person_id)}`} className="who">{c.name}</a> <span className="pill weak">partly cleared, still open</span>
                  <div className="mut sm">{c.reasons.find((r) => /reimbursement|delegation/.test(r))}</div></li>
              ))}
              {cleared.length === 0 && <li className="mut">Nobody cleared yet.</li>}
            </ul>
          </section>
        </aside>
      </div>
      <ModelPanel sh={sh} />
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

// ---------- Cases list ----------

function CasesList({ sh }: { sh: Shared }) {
  const { cases, draftBy } = sh
  const [q, setQ] = useState('')
  const [tab, setTab] = useState<'open' | 'cleared'>('open')
  const pool = cases.filter((c) => (tab === 'open' ? c.verdict !== 'innocent' : c.verdict === 'innocent'))
  const shown = pool.filter((c) => `${c.name} ${c.title} ${c.person_id}`.toLowerCase().includes(q.trim().toLowerCase()))
  return (
    <>
      <div className="pagehead">
        <div><h1>Cases</h1>
          <p className="lede">Everyone a rule found something about, strongest evidence first. Open a person to see the evidence trail back to the ledger and the documents.</p></div>
        <div className="chips">
          <button className={`chipbtn ${tab === 'open' ? 'on' : ''}`} onClick={() => setTab('open')}>Proven + open · {cases.filter((c) => c.verdict !== 'innocent').length}</button>
          <button className={`chipbtn ${tab === 'cleared' ? 'on' : ''}`} onClick={() => setTab('cleared')}>Cleared · {cases.filter((c) => c.verdict === 'innocent').length}</button>
        </div>
      </div>
      <section className="card">
        <input className="search" placeholder="Search a name, role or ID" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search cases" />
        <div className="people">
          {shown.map((c) => (
            <a key={c.person_id} className="person" href={`#/case/${encodeURIComponent(c.person_id)}`}>
              <span className="pname">{c.name}</span>
              <PillTag p={statusOf(c, draftBy[c.person_id])} />
              <span className="mut sm">{c.title} · {c.person_id}</span>
              <span className="mut sm">{c.at_stake ? `USD ${money(c.at_stake)}` : `${c.findings} findings`} · <Dots checks={c.checks} /></span>
              <span className="mut sm pdesc">{c.pattern}</span>
            </a>
          ))}
          {shown.length === 0 && <div className="mut">{cases.length ? 'Nobody matches.' : 'No cases yet. Run the pipeline for this dataset.'}</div>}
        </div>
      </section>
    </>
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
      <button className="btn small" disabled={busy} onClick={() => void run()}>{busy ? 'Judging…' : 'Judge with rules + Gemini (costs 0 units)'}</button>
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
    try { if (!draft || !['draft', 'submitted'].includes(draft.status)) await api.makeDraft(ds, personId); await sh.reload(); go(`/signoff/${encodeURIComponent(personId)}`) }
    catch (e) { setAerr(String((e as Error).message)) } finally { setBusy('') }
  }

  return (
    <>
      <a href="#/cases" className="back">← All cases</a>
      <div className="pagehead">
        <div>
          <div className="titlerow"><h1>{c.name}</h1><PillTag p={pill} /></div>
          <p className="lede">{c.title}{c.department ? `, ${c.department}` : ''} · {c.person_id}{c.employee_no ? ` · emp ${c.employee_no}` : ''} · rank {c.rank} · confidence {Math.round(c.confidence * 100)}%</p>
        </div>
        <div className="row">
          {c.verdict === 'knowing'
            ? <button className="btn primary" disabled={!!busy} onClick={() => void prepare()}>{busy || (draft && ['draft', 'submitted'].includes(draft.status) ? 'Open sign-off' : 'Prepare accusation')}</button>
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
          {c.ruleset?.ran && <RulesetCard r={c.ruleset} tech={tech} />}
          {c.team_engine?.ran && <TeamCheck t={c.team_engine} knowing={c.verdict === 'knowing'} tech={tech} />}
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

function RulesetCard({ r, tech }: { r: RulesetView; tech: boolean }) {
  const held = !r.ready && r.our_verdict === 'knowing'
  return (
    <section className="card" aria-labelledby="rs">
      <h2 id="rs">Evidence gate</h2>
      <p><span className={`pill ${r.ready ? 'ok' : held ? 'wrong' : 'weak'}`}>{r.ready ? 'Gate met' : held ? 'Held back' : 'Gate not met'}</span></p>
      <ul className="checks">
        <li className={r.money_rules.length ? 'ok' : 'no'}><span aria-hidden="true">{r.money_rules.length ? '✓' : '✕'}</span>Money reached this person{r.money_rules.length ? `: ${r.money_rules.join(', ')}` : ''}</li>
        <li className={r.acts.length ? 'ok' : 'opt'}><span aria-hidden="true">{r.acts.length ? '✓' : '–'}</span>Own act documented{r.acts.length ? `: ${r.acts.join(', ')}` : ''}</li>
        <li className={r.green.length ? 'no' : 'ok'}><span aria-hidden="true">{r.green.length ? '✕' : '✓'}</span>{r.green.length ? `Innocent explanation on file: ${r.green.join(', ')}` : 'No innocent explanation on the same entries'}</li>
      </ul>
      {held && <p className="mut sm">Our own rules pointed at this person, but no money-trail rule does. Whoever keyed, overrode or posted on instruction is not accused unless the money reached them.</p>}
      {r.facts.length > 0 && <ul className="mut sm">{r.facts.slice(0, 5).map((f, i) => <li key={i}>{f}</li>)}</ul>}
      <Tech on={tech}>evidence rules · gate (RULES.md section 7) on the cached documents · 0 units, 0 tokens · a score is never enough</Tech>
    </section>
  )
}

function TeamCheck({ t, knowing, tech }: { t: TeamView; knowing: boolean; tech: boolean }) {
  const red = t.red.length > 0
  const line = red ? `The independent rules mark this person RED: ${t.red.join(', ')}`
    : t.amber.length ? `The independent rules have leads only: ${t.amber.join(', ')}` : 'The independent rules have no finding for this person'
  return (
    <section className="card" aria-labelledby="team">
      <h2 id="team">Independent rule check</h2>
      <p><span className={`pill ${t.agrees ? 'ok' : 'open'}`}>{t.agrees ? 'Agrees' : 'Differs'}</span> {line}</p>
      {!t.agrees && <p className="mut sm">{knowing ? 'The evidence gate is met, but the independent rules have no RED: read the evidence before signing.'
        : 'The independent rules mark RED, but the evidence gate is not met: check what they saw.'}</p>}
      {t.facts.length > 0 && <ul className="mut sm">{t.facts.slice(0, 4).map((f, i) => <li key={i}>{f}</li>)}</ul>}
      <Tech on={tech}>teamrules · the team's document rule engine (RULES.md), run on the same cached documents · 0 units, 0 tokens</Tech>
    </section>
  )
}

// ---------- Sign-off ----------

function SignOffList({ sh }: { sh: Shared }) {
  const accused = new Set(sh.drafts.filter((d) => d.status === 'submitted').map((d) => d.person_id))
  const list = sh.drafts.filter((d) => !['rejected', 'superseded'].includes(d.status) && !(d.status === 'draft' && accused.has(d.person_id)))
  return (
    <>
      <div className="pagehead"><div><h1>Sign-off</h1><p className="lede">Drafted accusations. Nothing is sent without your signature.</p></div></div>
      <section className="card main">
        <table className="tbl">
          <thead><tr><th>Person</th><th>Entries</th><th>Documents</th><th>Confidence</th><th>Status</th></tr></thead>
          <tbody>
            {list.map((d) => (
              <tr key={d.draft_id} className="clickrow" onClick={() => go(`/signoff/${encodeURIComponent(d.person_id)}`)}>
                <td><a className="who" href={`#/signoff/${encodeURIComponent(d.person_id)}`}>{d.name}</a></td>
                <td>{d.transaction_ids.length}</td><td>{d.document_ids.length}</td><td>{Math.round(d.confidence * 100)}%</td>
                <td>{d.status === 'draft' && accused.has(d.person_id)
                  ? <span className="pill weak">Already accused</span>
                  : d.status === 'draft'
                  ? <a className="pill ready pill-link" href={`#/signoff/${encodeURIComponent(d.person_id)}`} onClick={(e) => e.stopPropagation()}>Ready to sign →</a>
                  : <PillTag p={statusOf({ verdict: 'knowing' }, d)} />}</td>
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
  const [remote] = useAsync<Remote | null>(() => (draft ? api.remote(ds).catch(() => null) : Promise.resolve(null)), [ds, draft?.status])
  const [read, setRead] = useState(false)
  const [typed, setTyped] = useState('')
  const [by, setBy] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [text, setText] = useState(draft?.reasoning ?? '')
  const [saving, setSaving] = useState('')
  const [saveErr, setSaveErr] = useState('')
  useEffect(() => { setText(draft?.reasoning ?? '') }, [draft?.draft_id, draft?.reasoning])

  if (!draft) return (
    <>
      <a href={`#/case/${encodeURIComponent(personId)}`} className="back">← Back to the case</a>
      <div className="banner">No draft for this person. A draft is created from the case once its evidence bar is complete.</div>
    </>
  )
  if (!c) return <div className="mut">Loading…</div>

  const caseDocs = new Set(c.documents.map((d) => d.document_id))
  const caseEntries = new Set([...c.signals.flatMap((s) => s.entry_ids), ...c.benefit.flatMap((b) => b.entry_ids)])
  const strayEntries = draft.transaction_ids.filter((e) => !caseEntries.has(e))   // cited, but no rule hit or benefit backs it
  const already = (remote?.accusations ?? []).find((a) => a.name.toLowerCase() === draft.name.toLowerCase())
  const sentHere = draft.status === 'submitted'
  const checks: Check[] = [
    ...c.tier0.checks.filter((x) => x.required),
    { id: 'docs', label: 'Every cited document came from our PBC responses', ok: draft.document_ids.length > 0 && draft.document_ids.every((d) => caseDocs.has(d)), required: true },
    { id: 'entries', label: 'Every cited entry is in the case', ok: draft.transaction_ids.length > 0 && strayEntries.length === 0, required: true },
    { id: 'name', label: 'Name and ID match the staff directory', ok: draft.name === c.name && (!c.employee_no || !draft.employee_id || draft.employee_id === c.employee_no), required: true },
    { id: 'dup', label: 'Not already accused on the server (this team)', ok: sentHere || !already, required: true },
  ]
  const failing = checks.filter((x) => !x.ok)
  const nameOk = typed.trim().toLowerCase() === draft.name.toLowerCase()
  const editable = draft.status === 'draft'
  const canSend = editable && failing.length === 0 && read && nameOk && by.trim().length >= 2 && !busy && text === draft.reasoning
  async function save(change: { reasoning?: string; transaction_ids?: string[]; document_ids?: string[] }) {
    setSaving(change.reasoning != null ? 'reasoning' : 'ids'); setSaveErr('')
    try { await api.editDraft(draft.draft_id, { by: by.trim() || 'auditor', ...change }); await sh.reload() }
    catch (e) { setSaveErr(String((e as Error).message)) } finally { setSaving('') }
  }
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
            <dt>Entries cited</dt><dd className="chips">{draft.transaction_ids.map((e) => (
              <span key={e} className={`chipx ${caseEntries.has(e) ? '' : 'stray'}`} title={caseEntries.has(e) ? '' : 'Not in this case'}>
                <EntryChip id={e} open={sh.open} />
                {editable && draft.transaction_ids.length > 1 &&
                  <button className="x-sm" aria-label={`Remove ${e}`} disabled={!!saving} onClick={() => void save({ transaction_ids: draft.transaction_ids.filter((t) => t !== e) })}>×</button>}
              </span>))}</dd>
            <dt>Documents cited</dt><dd>{draft.document_ids.length} of 20 allowed · all from our PBC responses
              <div className="chips">{draft.document_ids.map((d) => (
                <span key={d} className={`chipx ${caseDocs.has(d) ? '' : 'stray'}`}>
                  <button className="link sm" onClick={() => sh.open({ kind: 'doc', id: d, name: c.documents.find((x) => x.document_id === d)?.filename ?? d })}>
                    {c.documents.find((x) => x.document_id === d)?.filename ?? d}</button>
                  {editable && draft.document_ids.length > 1 &&
                    <button className="x-sm" aria-label={`Remove ${d}`} disabled={!!saving} onClick={() => void save({ document_ids: draft.document_ids.filter((x) => x !== d) })}>×</button>}
                </span>))}</div></dd>
          </dl>
          <label className="lbl" htmlFor="reason">Reasoning the judges will read</label>
          <textarea id="reason" rows={10} readOnly={!editable} value={text} onChange={(e) => setText(e.target.value)} />
          <div className="row sm">
            <span className={`mut ${text.trim().length < 50 || text.length > 4000 ? 'bad' : ''}`}>{text.length.toLocaleString()} of 50–4,000 characters · written by {draft.reasoning_source}</span>
            {editable && text !== draft.reasoning && <>
              <button className="btn sm primary" disabled={!!saving || text.trim().length < 50 || text.length > 4000} onClick={() => void save({ reasoning: text })}>{saving === 'reasoning' ? 'Saving…' : 'Save wording'}</button>
              <button className="btn sm" onClick={() => setText(draft.reasoning)}>Undo</button></>}
          </div>
          {saveErr && <p className="bad sm">{saveErr}</p>}
          <Tech on={tech}>accuse/service.py · reasoning from a compact evidence packet (never raw files) · {modelsLine(sh)}</Tech>
        </section>

        <aside className="side">
          <section className="card" aria-labelledby="checks">
            <h2 id="checks">Checks before sending</h2>
            <ul className="checks">{checks.map((x) => <li key={x.id} className={x.ok ? 'ok' : 'no'}><span aria-hidden="true">{x.ok ? '✓' : '✕'}</span>{x.label}</li>)}</ul>
            <Tech on={tech}>Code checks · documents vs our PBC cache · names vs staff directory · server list via GET /api/{ds}/accuse</Tech>
          </section>
          {draft.status !== 'draft' && !sentHere && (
            <section className="card"><h2>Your signature</h2>
              <p className="mut">{draft.status === 'rejected' ? `This draft was rejected${draft.approved_by ? ` by ${draft.approved_by}` : ''}. Make a fresh draft to review and sign it again.`
                : draft.status === 'superseded' ? 'A newer draft replaced this one.'
                : `This draft is ${draft.status}; only an open draft can be signed.`}</p>
              <button className="btn primary wide" disabled={busy} onClick={async () => {
                setBusy(true); setErr('')
                try { await api.makeDraft(ds, personId); await sh.reload() } catch (e) { setErr(String((e as Error).message)) } finally { setBusy(false) }
              }}>{busy ? 'Drafting…' : 'Re-draft (sends nothing)'}</button>
              {err && <p className="bad sm">{err}</p>}</section>
          )}
          {sentHere && (
            <section className="card"><h2>Your signature</h2>
              <p className="mut">Signed by {draft.approved_by ?? 'the reviewer'} and sent. Nothing more to sign for this person.</p></section>
          )}
          {!sentHere && draft.status === 'draft' && (
            <section className="card" aria-labelledby="sign">
              <h2 id="sign">Your signature</h2>
              <label className="check"><input type="checkbox" checked={read} onChange={(e) => setRead(e.target.checked)} /> I have read the cited documents and stand behind this accusation.</label>
              <label className="lbl">Type the person's full name<input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={draft.name} /></label>
              <label className="lbl">Approved by<input value={by} onChange={(e) => setBy(e.target.value)} placeholder="your name" /></label>
              <button className="btn danger wide" disabled={!canSend} onClick={() => void send()}>{busy ? 'Sending…' : 'Sign and send'}</button>
              {!canSend && !busy && <ul className="needed">
                {failing.map((f) => <li key={f.id}>{f.label}</li>)}
                {text !== draft.reasoning && <li>Save or undo the wording change</li>}
                {!read && <li>Tick “I have read the cited documents”</li>}
                {!nameOk && <li>Type “{draft.name}”</li>}
                {by.trim().length < 2 && <li>Fill in “Approved by”</li>}
              </ul>}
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

// ---------- Pipeline: each step is one backend call; only "Request documents" spends units (with confirmation) ----------

type StepLog = { label: string; status: 'running' | 'done' | 'failed' | 'stopped' | 'idle'; lines: JobLine[]; started?: string; finished?: string | null } | null
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))

function PipelineSteps({ sh, log, calls, units }: { sh: Shared; log: RunLog; calls: number; units: number }) {
  const { ds, cases, drafts, eff } = sh
  const [m, , reMetrics] = useAsync<ScreeningMetrics>(() => api.screeningMetrics(ds), [ds])
  const [scr, , reScr] = useAsync<Screening>(() => api.screening(ds), [ds])
  const [, , reTri] = useAsync(() => api.triageList(ds).catch(() => []), [ds])
  const [aud, , reAud] = useAsync(() => api.extractAudit(ds).catch(() => ({ types: [] as AuditType[] })), [ds, eff?.units])
  const [out, setOut] = useState<StepLog>(null)
  const [busy, setBusy] = useState('')
  const models = eff?.models ?? {}
  const short = (t: string) => (models[t] ?? t).replace(/^gemini-/, 'Gemini ')

  // each step is a backend job (like the team UI): poll its log every 0.7 s and show every line as it arrives
  async function run(label: string, step: string, useModel = true) {
    setBusy(label); setOut({ label, status: 'running', lines: [] })
    try {
      let j: Job
      if (step === 'finalrules') {           // spends units: a person confirms the cap first
        const left = Math.max(0, (eff?.budget ?? 0) - (eff?.units ?? 0)), cap = Math.min(130, left)
        if (!window.confirm(`Request the evidence the rules ask for on ${ds}? Spends at most ${cap} units in this run (${left} left). Nothing is sent without sign-off.`)) { setOut(null); return }
        j = await api.finalRules(ds, cap)
      } else j = await api.pipelineStep(ds, step, useModel)
      setOut({ label, status: j.status as 'running', lines: j.lines, started: j.started })
      while (j.status === 'running') {
        await wait(700)
        j = await api.job(j.id!)
        setOut({ label, status: j.status as 'running', lines: j.lines, started: j.started, finished: j.finished })
      }
      await sh.reload(); reMetrics(); reScr(); reTri(); reAud()
    } catch (e) {
      setOut((o) => ({ label, status: 'failed', lines: [...(o?.lines ?? []), { ts: new Date().toISOString(), stage: label, level: 'error', text: String((e as Error).message) }] }))
    } finally { setBusy('') }
  }
  const logBox = useRef<HTMLDivElement>(null)
  useEffect(() => { logBox.current?.scrollTo({ top: logBox.current.scrollHeight }) }, [out?.lines.length])

  const duck = m?.engines.duckdb, ch = m?.engines.clickhouse
  const open = cases.filter((c) => c.verdict !== 'innocent'), cleared = cases.filter((c) => c.verdict === 'innocent')
  const knowing = cases.filter((c) => c.verdict === 'knowing').length
  const docs = eff?.documents_read ?? (aud?.types ?? []).reduce((a, t) => a + t.documents, 0)
  const sent = drafts.filter((d) => d.status === 'submitted')

  type Step = { title: string; text: string; cost: string[]; status: string; action: ReactNode }
  const runBtn = (label: string, step: string, text = 'Run', primary = true, useModel = true) =>
    <button key={text} className={`btn ${primary ? 'primary' : ''}`} disabled={!!busy} onClick={() => void run(label, step, useModel)}>
      {busy === label ? 'Running…' : <><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true"><path d="M8 5.5v13l11-6.5z" /></svg>{text}</>}
    </button>
  const steps: Step[] = [
    { title: 'Ledger ingestion', text: 'Ledger and company records are free downloads, loaded into DuckDB, then copied into ClickHouse (MergeTree) once per dataset.',
      cost: ['no units', 'no tokens', 'DuckDB', 'ClickHouse'],
      status: duck ? `Loaded ${duck.ledger_rows.toLocaleString()} ledger lines (${(duck.entries ?? 0).toLocaleString()} entries).` : scr?.run ? `Loaded: ${scr.run.entries.toLocaleString()} journal entries on file.` : 'Not loaded yet for this dataset.',
      action: runBtn('Ledger ingestion', 'load') },
    { title: 'Ledger screening', text: 'SQL rules over every journal line (segregation of duties, approval limits, duplicates, payees not in the master, ...). Thresholds come from the company\'s own policies and data. ClickHouse runs the same rules alongside and checks it finds the same hits.',
      cost: ['no units', 'no tokens', 'DuckDB', 'ClickHouse'],
      status: scr?.run ? `${scr.run.entries.toLocaleString()} entries screened with ${sh.rules.length} ledger SQL rules (the document rules run in step 5).${ch ? ` ClickHouse ran ${ch.rules_ok} of them (the others are DuckDB only) in ${(ch.rules_ms / 1000).toFixed(2)} s; ${ch.parity_ok} of ${ch.rules_ok} give identical hits.` : ''}` : 'Not screened yet.',
      action: runBtn('Ledger screening', 'screen') },
    { title: 'Risk ranking', text: 'Scores every person from the rule hits by role (who prepared, approved, keyed the bank account) and how many independent rule families point at them. Innocent look-alikes are cleared here. Used for the overview; the rule set picks what to request.',
      cost: ['no units', 'no tokens'],
      status: cases.length ? `${cases.length} people ranked: ${knowing} accusation-ready, ${open.length - knowing} open, ${cleared.length} cleared.` : 'Not ranked yet.',
      action: runBtn('Risk ranking', 'rank') },
    { title: 'Evidence requests', text: 'The ledger rules (F1–F13) pick one ledger entry per lead and clear look-alikes for free. Round 2 then asks for the first payslip of anyone whose own act is documented, to see where the money went. One unit per entry, never the same entry twice.',
      cost: ['1 unit per entry', 'Cortea PBC', 'no tokens to choose'],
      status: `${eff?.units ?? 0} of ${eff?.budget ?? 0} units used on ${eff?.requested_ids ?? 0} entries; they came with ${eff?.documents ?? 0} documents, ${eff?.documents_downloaded ?? 0} downloaded.`,
      action: <div className="row">
        {runBtn('Evidence requests', 'finalrules')}
        <a className="btn" href="#/overview">Open the plan</a>
      </div> },
    { title: 'Evidence review and gate', text: 'Code reads HTML, CSV and text PDFs for free; scans and photographs are read once by the cheapest model. The evidence gate then decides: accusation-ready needs a money-trail rule on the person, their own act, and no innocent explanation on the same entries. Whoever only keyed, overrode or posted on instruction is held back. No model decides a verdict.',
      cost: ['no units', `${short('tier1')} for scans only`, 'verdict: no tokens'],
      status: cases.length ? `${docs} documents read; ${knowing} accusation-ready, ${open.length - knowing} open, ${cleared.length} cleared.` : 'No cases yet.',
      action: <div className="row">
        {runBtn('Evidence review and gate', 'judge')}
        {runBtn('Evidence review and gate (no scan reading)', 'judge', 'Skip scan reading (0 tokens)', false, false)}
      </div> },
    { title: 'Accusation drafts', text: 'Writes a draft for every accusation-ready person: the scheme\'s entries, the documents we received and the rule findings as reasoning. Sends nothing.',
      cost: ['no units', 'no tokens'],
      status: `${drafts.filter((d) => d.status === 'draft').length} drafts waiting, ${drafts.filter((d) => d.status === 'rejected').length} rejected.`,
      action: runBtn('Accusation drafts', 'drafts') },
    { title: 'Sign-off', text: 'A person reads the draft, types the name and signs. Only that click sends it. The dashboard itself sits behind a password and a Vonage SMS code.',
      cost: ['free call', 'Vonage Verify'],
      status: ds === 'practice' ? `${sent.length} filed: ${sent.filter((d) => d.correct === true).length} correct, ${sent.filter((d) => d.correct === false).length} wrong.` : `${sent.length} filed.`,
      action: <a className="btn" href="#/signoff">Open the drafts</a> },
  ]

  return (
    <>
      <div className="steps">
        {steps.map((st, i) => (
          <section key={st.title} className="card step" aria-label={st.title}>
            <div className="step-no">{i + 1}</div>
            <div style={{ minWidth: 0 }}>
              <h2>{st.title}</h2>
              <p className="mut step-text">{st.text}</p>
              <p className="step-status">{st.status}</p>
              <div className="cost"><span className="mut">Cost:</span>{st.cost.map((c) => <span key={c} className="chip">{c}</span>)}</div>
              {st.action}
              {out && out.label.startsWith(st.title) && (
                <div className="joblog step-log run-log" aria-live="polite" ref={logBox}>
                  <div className="state">{out.status === 'running' ? <span className="dots">{out.label}: working</span> : out.status === 'done' ? `${out.label}: finished` : `${out.label}: failed. The last lines say why.`}</div>
                  {out.lines.slice(-150).map((l, i) => (
                    <div key={i} className={`line ${l.level === 'error' ? 'err-line' : l.level === 'warn' ? 'warn-line' : l.level === 'detail' ? 'live-line' : ''}`}>
                      <span className="ts">{clock(l.ts)}</span>{l.text}</div>))}
                  {out.status === 'running' && <div className="line state">▍</div>}
                </div>
              )}
            </div>
          </section>
        ))}
      </div>

      <section className="card" aria-labelledby="costs">
        <div className="cardhead flush"><h2 id="costs">What each step cost</h2></div>
        <div className="scroll-x">
          <table className="tbl">
            <thead><tr><th>Step</th><th>Model</th><th className="num">Calls</th><th className="num">Cached</th><th className="num">Tokens in</th><th className="num">Tokens out</th><th className="num">Cost</th></tr></thead>
            <tbody>
              <tr><td>Screening, ranking, verdict rules, HTML/CSV parsing</td><td className="mono">no model (code)</td><td className="num">–</td><td className="num">–</td><td className="num">0</td><td className="num">0</td><td className="num">$0</td></tr>
              {log.tokens.steps.map((x, i) => (
                <tr key={i}><td>{STEP_LABEL[x.step] ?? x.step}</td><td className="mono">{x.model}</td><td className="num">{x.calls - (x.cached ?? 0)}</td><td className="num">{x.cached ?? 0}</td>
                  <td className="num">{x.tokens_in.toLocaleString()}</td><td className="num">{x.tokens_out.toLocaleString()}</td><td className="num">${x.cost_usd.toFixed(4)}</td></tr>))}
            </tbody>
          </table>
        </div>
        <p className="mut sm">{calls.toLocaleString()} challenge-API calls logged. Units: <b>{eff?.units ?? 0} of {eff?.budget ?? 0} on the current token</b> (this is what the budget counts)
          {(log.units_by_token ?? []).length > 1 && `; the log also holds ${units - (eff?.units ?? 0)} units spent with an earlier token (${(log.units_by_token ?? []).map((t) => `${t.token}: ${t.units}`).join(', ')}), which had its own budget`}.
          Calls are counted per HTTP status, so a rejected or repeated call shows in the log without being a unit or a filed accusation.
          Total model cost ${log.tokens.cost_usd.toFixed(3)} for {(log.tokens.tokens_in + log.tokens.tokens_out).toLocaleString()} tokens.</p>
      </section>
      {(log.failed_downloads ?? 0) > 0 && <FailedDownloads sh={sh} n={log.failed_downloads ?? 0} />}
    </>
  )
}

function FailedDownloads({ sh, n }: { sh: Shared; n: number }) {
  const [msg, setMsg] = useState('')
  const [busy, setBusy] = useState(false)
  return (
    <div className="banner bad">{n} document download{n === 1 ? '' : 's'} got no answer or an error. {msg}
      <button className="btn small" disabled={busy} onClick={async () => { setBusy(true); try { const r = await api.downloadMissing(sh.ds); setMsg(`Fetched ${r.downloaded}, ${r.failed} still failing.`); await sh.reload() } catch (e) { setMsg(String((e as Error).message)) } finally { setBusy(false) } }}>
        {busy ? 'Fetching…' : 'Fetch them again (costs 0 units)'}</button></div>
  )
}

// ---------- Run everything (one background job, live log) ----------

const clock = (ts: string) => { const d = new Date(ts); return Number.isNaN(d.getTime()) ? ts.slice(11, 19) : d.toLocaleTimeString('en-GB') }

function RunPanel({ sh }: { sh: Shared }) {
  const { ds } = sh
  const [job, setJob] = useState<Job | null>(null)
  const [err, setErr] = useState('')
  const [useModel, setUseModel] = useState(true)
  const [spend, setSpend] = useState(true)
  const [fresh, setFresh] = useState(true)
  const [now, setNow] = useState(Date.now())
  const running = job?.status === 'running'
  const logRef = useRef<HTMLDivElement>(null)

  const poll = useCallback(async () => {
    try { setJob(await api.pipeline(ds)); setErr('') } catch (e) { setErr((e as Error).message) }
  }, [ds])
  useEffect(() => { void poll() }, [poll])
  useEffect(() => {
    if (!running) return
    const a = setInterval(() => void poll(), 1500), b = setInterval(() => setNow(Date.now()), 1000)
    return () => { clearInterval(a); clearInterval(b) }
  }, [running, poll])
  const prev = useRef(job?.status)
  useEffect(() => {                              // a run just ended: refresh every card on the page
    if (prev.current === 'running' && job && job.status !== 'running') void sh.reload()
    prev.current = job?.status
  }, [job, sh])
  useEffect(() => { logRef.current?.scrollTo({ top: logRef.current.scrollHeight }) }, [job?.lines.length, job?.live?.recent?.[0]?.ts])

  async function start() {
    if (spend) {
      const left = Math.max(0, (sh.eff?.budget ?? 0) - (sh.eff?.units ?? 0))
      if (!window.confirm(`This run may request new evidence on ${ds}, which spends metered units (${left} of ${sh.eff?.budget ?? '?'} left). `
        + 'The evidence rules choose the entries (at most 130 units per run). Each entry is requested once and kept on file. Nothing is ever sent without sign-off. Start?')) return
    }
    try { setJob(await api.pipelineRun(ds, useModel, spend, fresh)); setErr('') } catch (e) { setErr((e as Error).message) }
  }
  async function stop() { try { setJob(await api.pipelineStop(ds)) } catch (e) { setErr((e as Error).message) } }

  const stages = job?.stages ?? []
  const state = (st: string) => job?.skipped.includes(st) ? 'skip' : job?.done_stages.includes(st) ? 'done'
    : job?.stage === st ? (running ? 'run' : job?.status === 'done' ? 'done' : 'fail') : 'todo'
  const t0 = job?.started ? Date.parse(job.started) : 0
  const t1 = job?.finished ? Date.parse(job.finished) : now
  const secs = t0 ? Math.max(0, Math.round((t1 - t0) / 1000)) : 0
  const elapsed = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}`
  const lv = job?.live
  const head = !job || job.status === 'idle' ? 'No run yet on this dataset'
    : running ? `Running · ${job.stage}` : job.status === 'done' ? 'Finished' : job.status === 'stopped' ? 'Stopped' : 'Failed'

  return (
    <section className="card runpanel" aria-labelledby="runall">
      <div className="cardhead flush">
        <div><div className="eyebrow">Audit run</div><h2 id="runall">Full audit run</h2></div>
        <span className={`pill ${running ? 'open' : job?.status === 'done' ? 'ok' : job?.status === 'failed' ? 'wrong' : 'weak'}`}>
          {running && <span className="pulse" aria-hidden="true" />}{head}{t0 ? ` · ${elapsed}` : ''}</span>
      </div>
      <div className="run-controls">
        <label className="toggle"><input type="checkbox" checked={useModel} disabled={running} onChange={(e) => setUseModel(e.target.checked)} /> AI document reading</label>
        <label className="toggle"><input type="checkbox" checked={spend} disabled={running} onChange={(e) => setSpend(e.target.checked)} /> Request new evidence (metered)</label>
        <label className="toggle" title="Clears the cases, drafts, rule findings and screening results first. Documents already paid for are kept, so they are never requested (or billed) again."><input type="checkbox" checked={fresh} disabled={running} onChange={(e) => setFresh(e.target.checked)} /> Clean run</label>
        {running
          ? <button className="btn" onClick={() => void stop()}>Stop after current stage</button>
          : <button className="btn primary" onClick={() => void start()}>
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true"><path d="M8 5.5v13l11-6.5z" /></svg>
              {job && job.status !== 'idle' ? 'Run again' : 'Start run'}</button>}

      </div>
      {err && <div className="banner bad">{err}</div>}
      <p className="mut sm">A clean run clears earlier cases, drafts and rule results, then applies every rule again. Evidence already paid for stays on file and is never requested twice, so a rerun pays only for new entries: {sh.eff?.units ?? 0} of {sh.eff?.budget ?? 0} units are used across all runs so far.</p>
      {job && job.status !== 'idle' && <>
        <ol className="run-stages">
          {stages.map((st) => <li key={st} className={state(st)}><span aria-hidden="true">{{ done: '✓', run: '', skip: '–', fail: '✕', todo: '' }[state(st)]}</span>{st}</li>)}
        </ol>
        <div className="run-stats" aria-live="polite">
          <div><b>{lv?.units ?? 0}</b><span>New units, this run</span></div>
          <div><b>{Math.max(0, (sh.eff?.units ?? 0) - (running ? 0 : (lv?.units ?? 0)))}</b><span>{running ? 'Units used, all runs' : 'Units used, earlier runs'}</span></div>
          <div><b>{lv?.pbc_requests ?? 0}</b><span>New evidence requests</span></div>
          <div><b>{lv?.downloads ?? 0}</b><span>Files downloaded</span></div>
          <div><b>{lv?.llm_calls ?? 0}</b><span>Model calls</span></div>
          <div><b>{(lv?.tokens ?? 0).toLocaleString()}</b><span>Tokens · ${(lv?.cost_usd ?? 0).toFixed(3)}</span></div>
          {job.summary?.proven != null && <div><b>{job.summary.proven}</b><span>Accusation-ready · {job.summary.drafts} drafts</span></div>}
        </div>
        <div className="joblog run-log" ref={logRef} role="log" aria-live="polite">
          {job.lines.map((l, i) => (
            <div key={i} className={`line ${l.level === 'error' ? 'err-line' : l.level === 'warn' ? 'warn-line' : ''}`}>
              <span className="ts">{clock(l.ts)}</span><span className="stg">{l.stage || 'Run'}</span>{l.text}</div>))}
          {running && (lv?.recent ?? []).slice(0, 6).reverse().map((r, i) => (
            <div key={`r${i}`} className="line live-line"><span className="ts">{r.ts}</span><span className="stg">{r.kind === 'api' ? 'Audit API' : 'Model'}</span>{r.text}</div>))}
          {running && <div className="line state">▍</div>}
        </div>
      </>}
      <Tech on={sh.tech}>jobs.py run_pipeline in a backend thread · log polled every 1.5 s · live counters from app.api_calls + app.llm_calls · never accuses</Tech>
    </section>
  )
}

// ---------- Run log ----------

function AuditCard({ sh }: { sh: Shared }) {
  const [a] = useAsync<{ types: AuditType[] }>(() => api.extractAudit(sh.ds), [sh.ds, sh.eff?.units])
  if (!a || a.types.length === 0) return null
  const weak = a.types.filter((t) => t.spot_agreement != null && t.spot_agreement < 0.8)
  const anyAdded = a.types.some((t) => t.fields_added.length > 0)   // the column only shows when the model added a field
  return (
    <section className="card main">
      <div className="cardhead"><h2>Did the code read every document correctly?</h2></div>
      <p className="mut sm">Coverage = share of each document's text (letterhead excluded) captured as fields or tables. One document per type,
        the worst-covered, is re-read by the small model and compared. {weak.length === 0 ? 'Every spot check agrees with the code; low coverage alone means free text the code does not need.' : `${weak.length} type(s) had gaps: their documents were filled by the model (code values always win).`}</p>
      <Tech on={sh.tech}>llm/extract_audit.py · coverage is free · spot check tier 1 · model-filled fields are marked on the document</Tech>
      <div className="scroll-x"><table className="tbl small">
        <thead><tr><th>Document type</th><th className="num">Docs</th><th className="num">Lowest coverage</th><th className="num">Spot check</th><th className="num">Filled</th>{anyAdded && <th>Fields added by model</th>}</tr></thead>
        <tbody>{a.types.map((t) => (
          <tr key={t.doc_type}><td className="mono">{t.doc_type}</td><td className="num">{t.documents}</td>
            <td className="num">{t.min_coverage == null ? '' : `${Math.round(t.min_coverage * 100)}%`}</td>
            <td className="num">{t.spot_agreement == null ? (t.flagged ? 'flagged' : '–') : <span className={`pill ${t.spot_agreement >= 0.8 ? 'ok' : 'need'}`}>{Math.round(t.spot_agreement * 100)}%</span>}</td>
            <td className="num">{t.filled || 0}</td>{anyAdded && <td className="mut sm">{t.fields_added.join(', ')}</td>}</tr>))}</tbody>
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
      <RunPanel sh={sh} />
      <PipelineSteps sh={sh} log={log} calls={calls} units={units} />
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
  const step = rid ? 2 : 1
  return (
    <main className="login-page">
      <div className="login-shell" data-enter>
        <section className="login-pane" aria-labelledby="login-title">
          <div className="brand"><span className="brand-mark"><Logo size={26} /></span><span className="logo">PaperTrail</span>
            <span className="login-tag">Audit quality agent</span></div>
          <form className="login-form" noValidate={false} onSubmit={(e) => {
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
            <ol className="login-steps" aria-label="Sign-in steps">
              <li className={step === 1 ? 'on' : 'done'} aria-current={step === 1 ? 'step' : undefined}><span>1</span>Password</li>
              <li className={step === 2 ? 'on' : ''} aria-current={step === 2 ? 'step' : undefined}><span>2</span>Code by SMS</li>
            </ol>
            <h1 id="login-title">{step === 1 ? 'Sign in to review cases' : 'Enter the code we texted you'}</h1>
            <p className="login-lead">{step === 1
              ? 'For auditors who check and sign accusations. Nothing reaches the challenge server without your signature.'
              : 'The code comes from Vonage Verify and works once, for a few minutes.'}</p>
            {step === 1 ? <>
              <label className="field">Name
                <input autoComplete="username" value={name} onChange={(e) => setName(e.target.value)} required autoFocus />
              </label>
              <label className="field">Password
                <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
              </label>
              <button className="btn primary wide login-go" disabled={busy || !name || !password}>{busy ? 'Checking…' : 'Send my code'}</button>
            </> : <>
              <label className="field">Code from SMS
                <input className="code-input" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{4,10}" maxLength={10}
                  value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))} required autoFocus />
              </label>
              <button className="btn primary wide login-go" disabled={busy || code.length < 4}>{busy ? 'Verifying…' : 'Verify and open cases'}</button>
              <button type="button" className="btn ghost wide" onClick={() => { setRid(''); setCode(''); setErr('') }}>Use another name</button>
            </>}
            {err && <div className="banner bad" role="alert">{err}</div>}
          </form>
          <p className="login-foot">Sessions last 12 hours · 3 code requests per 10 minutes</p>
        </section>
        <aside className="login-art" aria-hidden="true">
          <div className="chain-card">
            <div className="chain-title">Every accusation follows one chain</div>
            <ol className="login-chain">
              <li><b>Ledger entry</b><span>a rule flags it, free</span></li>
              <li><b>Document</b><span>bought once from the PBC</span></li>
              <li><b>Finding</b><span>benefit, override or concealment</span></li>
              <li className="sign"><b>Your signature</b><span>only then is it sent</span></li>
            </ol>
          </div>
          <dl className="login-facts">
            <div><dt>1M</dt><dd>ledger lines screened in seconds</dd></div>
            <div><dt>0</dt><dd>accusations sent automatically</dd></div>
          </dl>
        </aside>
      </div>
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
