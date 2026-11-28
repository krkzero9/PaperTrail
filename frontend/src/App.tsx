import { useCallback, useEffect, useMemo, useState } from 'react'
import { api, money } from './api'
import type { CaseBrief, CaseDetail, Dataset, Draft, Efficiency, LedgerEntry } from './api'
import './App.css'

// Findings panel styled to sit inside Cortea's review workflow: list -> finding -> evidence -> source record.

type Viewer = { kind: 'entry'; id: string } | { kind: 'doc'; id: string; name: string } | null

export default function App() {
  const [ds, setDs] = useState<Dataset>('practice')
  const [cases, setCases] = useState<CaseBrief[]>([])
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [eff, setEff] = useState<Efficiency | null>(null)
  const [sel, setSel] = useState<string | null>(null)
  const [filter, setFilter] = useState<'all' | 'knowing' | 'unclear' | 'innocent'>('all')
  const [error, setError] = useState('')

  const reload = useCallback(async () => {
    setError('')
    try {
      const [c, d, e] = await Promise.all([api.cases(ds), api.drafts(ds), api.efficiency(ds)])
      setCases(c); setDrafts(d); setEff(e)
    } catch (err) { setError(String((err as Error).message)) }
  }, [ds])
  useEffect(() => { void reload(); setSel(null) }, [reload])

  const draftBy = useMemo(() => {
    const m: Record<string, Draft> = {}
    for (const d of drafts) if (!m[d.person_id] || d.status !== 'rejected') m[d.person_id] = d
    return m
  }, [drafts])
  const shown = cases.filter((c) => filter === 'all' || c.verdict === filter)

  return (
    <div className="shell">
      <header className="top">
        <div className="brand">
          <span className="logo">◆</span>
          <div>
            <div className="product">Cortea · Audit Quality Agent</div>
            <div className="sub">PaperTrail fraud review: every conclusion traced to ledger entries and documents</div>
          </div>
        </div>
        <div className="ds">
          {(['practice', 'final'] as Dataset[]).map((d) => (
            <button key={d} className={d === ds ? 'on' : ''} onClick={() => setDs(d)}>{d}</button>
          ))}
          <button onClick={() => void reload()} title="Reload">↻</button>
          <AuthBox />
        </div>
      </header>
      <EfficiencyBar eff={eff} />
      {error && <div className="error">{error}</div>}
      <main className="body">
        <aside className="list">
          <div className="filters">
            {(['all', 'knowing', 'unclear', 'innocent'] as const).map((f) => (
              <button key={f} className={f === filter ? 'on' : ''} onClick={() => setFilter(f)}>
                {f} <span className="n">{f === 'all' ? cases.length : cases.filter((c) => c.verdict === f).length}</span>
              </button>
            ))}
          </div>
          {shown.length === 0 && <div className="empty">No findings yet. Run screening, scoring and cases for {ds}.</div>}
          {shown.map((c) => {
            const d = draftBy[c.person_id]
            return (
              <button key={c.person_id} className={`row ${sel === c.person_id ? 'sel' : ''}`} onClick={() => setSel(c.person_id)}>
                <div className="row1">
                  <span className={`badge ${c.verdict}`}>{c.verdict}</span>
                  <span className="name">{c.name}</span>
                  <Conf v={c.confidence} />
                </div>
                <div className="row2">
                  {c.title} · {c.independent_signals} signal{c.independent_signals === 1 ? '' : 's'} · {c.documents} docs
                  {d && <span className={`st ${d.status}`}>{d.status}{d.correct === true ? ' ✓' : d.correct === false ? ' ✗' : ''}</span>}
                </div>
                <div className="row3">{c.reasons[0]}</div>
              </button>
            )
          })}
        </aside>
        <section className="detail">
          {sel ? <CaseView key={`${ds}-${sel}`} ds={ds} personId={sel} draft={draftBy[sel]} eff={eff} onChange={reload} />
            : <div className="empty big">Select a finding to see its evidence chain.</div>}
        </section>
      </main>
    </div>
  )
}

function AuthBox() {
  const [st, setSt] = useState<Awaited<ReturnType<typeof api.authStatus>> | null>(null)
  const [name, setName] = useState('')
  const [rid, setRid] = useState('')
  const [code, setCode] = useState('')
  const [err, setErr] = useState('')
  const refresh = useCallback(() => { api.authStatus().then(setSt).catch(() => setSt(null)) }, [])
  useEffect(refresh, [refresh])
  if (!st) return null
  if (!st.enabled) return <span className="auth off" title={st.warning ?? ''}>2FA off</span>
  if (st.user) return <span className="auth">{st.user} · 2FA <button className="link" onClick={() => api.logout().then(refresh)}>log out</button></span>
  return (
    <span className="auth login">
      {!rid ? <>
        <input placeholder="reviewer name" value={name} onChange={(e) => setName(e.target.value)} />
        <button onClick={() => api.authStart(name).then((r) => { setRid(r.request_id); setErr('') }).catch((e) => setErr(e.message))}>Send code</button>
      </> : <>
        <input placeholder="SMS code" value={code} inputMode="numeric" onChange={(e) => setCode(e.target.value)} />
        <button onClick={() => api.authCheck(rid, code).then(() => { setRid(''); setCode(''); refresh() }).catch((e) => setErr(e.message))}>Verify</button>
      </>}
      {err && <span className="bad">{err}</span>}
    </span>
  )
}

function Conf({ v }: { v: number }) {
  return <span className="conf" title={`confidence ${v}`}><span style={{ width: `${Math.round(v * 100)}%` }} /><b>{Math.round(v * 100)}%</b></span>
}

function EfficiencyBar({ eff }: { eff: Efficiency | null }) {
  if (!eff) return <div className="eff">…</div>
  const pct = Math.min(100, (eff.units / Math.max(1, eff.budget)) * 100)
  return (
    <div className="eff">
      <div className="metric" title={`Budget counts ${eff.budget_scope === 'own' ? "PaperTrail's own spend" : "the whole team's server count"}`}>
        <span className="k">Metered units</span>
        <span className="meter"><span style={{ width: `${pct}%` }} /></span>
        <b>{eff.units} / {eff.budget}</b>
        <span className="mut">{eff.requested_ids} entries · {eff.documents} docs</span>
      </div>
      <div className="metric"><span className="k">LLM tokens</span><b>{eff.tokens.toLocaleString()}</b><span className="mut">{eff.llm_calls} calls · ${eff.cost_usd.toFixed(3)}</span></div>
      <div className="metric models">
        {eff.steps.map((s) => (
          <span key={`${s.step}${s.tier}`} className="chip" title={`${s.calls} calls, ${s.tokens_in} in / ${s.tokens_out} out, $${s.cost_usd}`}>
            T{s.tier} {s.step}: {s.model} · {(s.tokens_in + s.tokens_out).toLocaleString()}
          </span>
        ))}
        {eff.steps.length === 0 && <span className="mut">no model calls yet (tier 0 only)</span>}
      </div>
    </div>
  )
}

function CaseView({ ds, personId, draft, eff, onChange }: {
  ds: Dataset; personId: string; draft?: Draft; eff: Efficiency | null; onChange: () => Promise<void>
}) {
  const [c, setC] = useState<CaseDetail | null>(null)
  const [viewer, setViewer] = useState<Viewer>(null)
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')
  const [approving, setApproving] = useState<{ token: string; draft: Draft } | null>(null)

  useEffect(() => { api.case(ds, personId).then(setC).catch((e) => setErr(String(e.message))) }, [ds, personId])
  if (err) return <div className="error">{err}</div>
  if (!c) return <div className="empty big">Loading…</div>

  const key = new Set(c.tier0.key_findings)
  const findings = c.findings.map((f, i) => ({ ...f, i, key: key.has(i) })).filter((f) => f.strength !== 'weak' || f.key)
  const weak = c.findings.filter((f) => f.strength === 'weak').length
  const docName = (id: string | null) => c.documents.find((d) => d.document_id === id)?.filename ?? id ?? ''
  const cost = eff?.per_case[personId]

  async function act(label: string, fn: () => Promise<unknown>) {
    setBusy(label); setErr('')
    try { await fn(); await onChange() } catch (e) { setErr(String((e as Error).message)) } finally { setBusy('') }
  }

  return (
    <div className="case">
      <div className="head">
        <div>
          <h1>{c.name} <span className="mut">{c.person_id}</span></h1>
          <div className="mut">{c.title} · rank {c.rank} · score {c.score}</div>
        </div>
        <div className="verdict">
          <span className={`badge big ${c.verdict}`}>{c.verdict}</span>
          <Conf v={c.confidence} />
        </div>
      </div>

      <div className="why">
        <div><b>Rules (tier 0):</b> {c.tier0.verdict} {c.tier0.confidence} · {c.tier0.reasons.join('; ')}</div>
        {c.model.output && (
          <div><b>Judge ({c.model.name}, tier {c.model.tier}):</b> {String(c.model.output.verdict)} {String(c.model.output.confidence)}
            {c.model.output.scheme ? ` · ${String(c.model.output.scheme)}` : ''}</div>
        )}
        <div className="mut">Case cost: {c.tokens.tokens_in + c.tokens.tokens_out} tokens · ${c.tokens.cost_usd.toFixed(4)}
          {cost ? '' : ''} · {c.tokens.steps.map((s) => `${s.step}: ${s.model}`).join(', ') || 'no model calls'}</div>
      </div>

      <h2><span className="step">1</span> Data signals (rule hits)</h2>
      <table className="tbl">
        <thead><tr><th>Rule</th><th>Role</th><th>Weight</th><th>Amount</th><th>What the ledger shows</th><th>Entries</th></tr></thead>
        <tbody>
          {c.signals.filter((s) => s.weight >= 0.5).map((s, i) => (
            <tr key={i}>
              <td><code>{s.rule_id}</code><div className="mut">{s.severity} · {s.family}</div></td>
              <td>{s.role}</td><td>{s.contribution.toFixed(2)}</td><td className="num">{money(s.amount)}</td>
              <td>{s.explanation}</td>
              <td className="chips">
                {s.entry_ids.slice(0, 6).map((e) => <EntryChip key={e} id={e} open={setViewer} />)}
                {s.entry_ids.length > 6 && <span className="mut">+{s.entry_ids.length - 6}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <h2><span className="step">2</span> Document findings</h2>
      <table className="tbl">
        <thead><tr><th></th><th>Finding</th><th>Entry</th><th>Document</th></tr></thead>
        <tbody>
          {findings.map((f) => (
            <tr key={f.i} className={f.key ? 'key' : ''}>
              <td><span className={`str ${f.strength}`}>{f.strength}</span><div className="mut">{f.kind}</div></td>
              <td>{f.text}{f.key && <span className="keytag">deciding</span>}</td>
              <td>{f.entry_id && <EntryChip id={f.entry_id} open={setViewer} />}</td>
              <td>{f.document_id && <button className="link" onClick={() => setViewer({ kind: 'doc', id: f.document_id!, name: docName(f.document_id) })}>{docName(f.document_id)}</button>}</td>
            </tr>
          ))}
          {findings.length === 0 && <tr><td colSpan={4} className="mut">No document confirms knowing involvement yet.</td></tr>}
        </tbody>
      </table>
      {weak > 0 && <div className="mut small">{weak} weak findings (people only mentioned in documents) hidden.</div>}

      <h2><span className="step">3</span> People cleared and why</h2>
      {c.cleared_nearby.length === 0 && c.also_involved.length === 0 && <div className="mut">Nobody else handled these entries.</div>}
      <ul className="cleared">
        {c.cleared_nearby.map((p) => <li key={p.person_id}><b>{p.name}</b> <span className="mut">{p.title}</span> — {p.reason}</li>)}
        {c.also_involved.map((p) => <li key={p.person_id} className="also"><b>{p.name}</b> — also a suspect on these entries{p.reason ? `: ${p.reason}` : ''}</li>)}
      </ul>

      <h2><span className="step">4</span> Accusation</h2>
      {!draft && (c.verdict === 'knowing'
        ? <button className="btn" disabled={!!busy} onClick={() => act('draft', () => api.makeDraft(ds, personId))}>Create draft</button>
        : <div className="mut">No draft: verdict is {c.verdict}. Unsupported accusations count against us.</div>)}
      {draft && (
        <div className="draft">
          <div className="dmeta">
            <span className={`st ${draft.status}`}>{draft.status}</span>
            {draft.correct != null && <span className={draft.correct ? 'ok' : 'bad'}>{draft.correct ? 'correct' : 'wrong'}</span>}
            <span className="mut">{draft.transaction_ids.length} entries · {draft.document_ids.length} documents · reasoning by {draft.reasoning_source}</span>
          </div>
          <p className="reason">{draft.reasoning}</p>
          <div className="chips">{draft.transaction_ids.map((e) => <EntryChip key={e} id={e} open={setViewer} />)}</div>
          <div className="chips docs">{draft.document_ids.map((d) => (
            <button key={d} className="chip doc" onClick={() => setViewer({ kind: 'doc', id: d, name: docName(d) })}>{docName(d)}</button>
          ))}</div>
          {draft.response && <pre className="resp">{JSON.stringify(draft.response, null, 1)}</pre>}
          <div className="actions">
            {draft.status === 'draft' && <>
              <button className="btn primary" disabled={!!busy} onClick={() => act('review', async () => {
                const r = await api.review(draft.draft_id); setApproving({ token: r.approval_token, draft: r.draft })
              })}>Approve…</button>
              <button className="btn" disabled={!!busy} onClick={() => act('reject', () => api.reject(draft.draft_id, 'reviewer'))}>Reject</button>
            </>}
            {draft.status === 'submitted' && ds === 'final' &&
              <button className="btn" disabled={!!busy} onClick={() => act('withdraw', () => api.withdraw(draft.draft_id))}>Withdraw</button>}
            {busy && <span className="mut">{busy}…</span>}
          </div>
        </div>
      )}
      {err && <div className="error">{err}</div>}
      {approving && <ApproveDialog ds={ds} token={approving.token} draft={approving.draft}
        onClose={() => setApproving(null)} onDone={async () => { setApproving(null); await onChange() }} />}
      {viewer && <Viewer ds={ds} v={viewer} onClose={() => setViewer(null)} open={setViewer} />}
    </div>
  )
}

function EntryChip({ id, open }: { id: string; open: (v: Viewer) => void }) {
  return <button className="chip entry" onClick={() => open({ kind: 'entry', id })}>{id}</button>
}

function ApproveDialog({ ds, token, draft, onClose, onDone }: {
  ds: Dataset; token: string; draft: Draft; onClose: () => void; onDone: () => Promise<void>
}) {
  const [typed, setTyped] = useState('')
  const [by, setBy] = useState('')
  const [err, setErr] = useState('')
  const [sending, setSending] = useState(false)
  const ok = typed.trim().toLowerCase() === draft.name.toLowerCase() && by.trim().length >= 2
  return (
    <div className="modal" onClick={onClose}>
      <div className="dialog" onClick={(e) => e.stopPropagation()}>
        <h2>Send accusation to the {ds} challenge</h2>
        <p>
          This sends <b>{draft.name}</b> with {draft.transaction_ids.length} entries and {draft.document_ids.length} documents.
          {ds === 'final' ? ' On final it stands until withdrawn and a wrong one counts against us.'
            : ' Practice answers immediately; a wrong practice accusation is counted and cannot be withdrawn.'}
        </p>
        <label>Type the person's full name to confirm<input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={draft.name} autoFocus /></label>
        <label>Approved by<input value={by} onChange={(e) => setBy(e.target.value)} placeholder="your name" /></label>
        {err && <div className="error">{err}</div>}
        <div className="actions">
          <button className="btn" onClick={onClose}>Cancel</button>
          <button className="btn danger" disabled={!ok || sending} onClick={async () => {
            setSending(true); setErr('')
            try { await api.approve(draft.draft_id, { approval_token: token, typed_name: typed, approved_by: by }); await onDone() }
            catch (e) { setErr(String((e as Error).message)); setSending(false) }
          }}>{sending ? 'Sending…' : 'Approve and send'}</button>
        </div>
      </div>
    </div>
  )
}

function Viewer({ ds, v, onClose, open }: { ds: Dataset; v: NonNullable<Viewer>; onClose: () => void; open: (v: Viewer) => void }) {
  const [entry, setEntry] = useState<LedgerEntry | null>(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    setEntry(null); setErr('')
    if (v.kind === 'entry') api.entry(ds, v.id).then(setEntry).catch((e) => setErr(String(e.message)))
  }, [ds, v])
  return (
    <div className="drawer">
      <div className="dhead">
        <b>{v.kind === 'entry' ? `Ledger entry ${v.id}` : v.name}</b>
        {v.kind === 'doc' && <a href={api.docUrl(ds, v.id)} target="_blank" rel="noreferrer">open</a>}
        <button className="x" onClick={onClose}>×</button>
      </div>
      {err && <div className="error">{err}</div>}
      {v.kind === 'doc' && (/\.html?$/i.test(v.name)
        ? <iframe title={v.name} src={api.docUrl(ds, v.id)} sandbox="" className="preview" />
        : /\.(png|jpe?g|gif|webp)$/i.test(v.name)
          ? <div className="preview img"><img src={api.docUrl(ds, v.id)} alt={v.name} /></div>
          : <iframe title={v.name} src={api.docUrl(ds, v.id)} className="preview" />)}
      {v.kind === 'entry' && entry && (
        <div className="entry">
          <div className="mut">Source: {entry.source.file}, rows {entry.source.rows.join(', ')}</div>
          <div className="kv">
            {['entry_date', 'source', 'doc_ref', 'memo', 'preparer_name', 'approver_name', 'amount', 'counterparty'].map((k) =>
              entry.entry[k] != null && <div key={k}><span>{k}</span><b>{String(entry.entry[k])}</b></div>)}
          </div>
          <div className="scroll">
            <table className="tbl small">
              <thead><tr>{Object.keys(entry.lines[0] ?? {}).map((k) => <th key={k}>{k}</th>)}</tr></thead>
              <tbody>{entry.lines.map((l, i) => <tr key={i}>{Object.values(l).map((x, j) => <td key={j}>{x == null ? '' : String(x)}</td>)}</tr>)}</tbody>
            </table>
          </div>
          <h3>Documents for this entry</h3>
          {entry.documents.length === 0 && <div className="mut">None requested (no metered units spent on this entry).</div>}
          <div className="chips docs">{entry.documents.map((d) => (
            <button key={d.document_id} className="chip doc" onClick={() => open({ kind: 'doc', id: d.document_id, name: d.filename })}>
              {d.filename}{d.verified ? '' : ' (unverified)'}
            </button>
          ))}</div>
        </div>
      )}
    </div>
  )
}
