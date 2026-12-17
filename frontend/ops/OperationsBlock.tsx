import { Fragment, useEffect, useMemo, useState } from 'react'
import { Api, CompanyDetail, MODE_LABEL, MODES, notifyTasksChanged, OpsSkill, OpsTask, SkillInput, TASK_FINAL, TASK_STATUS } from './api'
import { fmtDateTime } from './CardParts'

// B-lite.3 (allkey-ops docs/tz-operations-b-lite.md, раздел 4): блок «Операции» в карточке компании —
// запуск скилла (задание в очередь ops_tasks) и таблица заданий компании. Проверки — на сервере;
// ошибки сервера (409 дубль, 403 режим, applies_when) показываются текстом detail.

export function TaskStatus({ t }: { t: OpsTask }) {
  return (
    <>
      <span className={`opsx-tst opsx-tst-${t.status}`}>{TASK_STATUS[t.status] || t.status}</span>
      {t.status_note && <div className="opsx-sub">{t.status_note}</div>}
    </>
  )
}

export function TaskPeriod({ t }: { t: OpsTask }) {
  if (!t.period) return <span className="opsx-muted">{TASK_FINAL.includes(t.status) ? '—' : 'определит агент'}</span>
  return <>{t.period}{t.period_by_agent && <div className="opsx-sub">определён агентом</div>}</>
}

export function TaskDetail({ t, isAdmin, agentUrl }: { t: OpsTask; isAdmin: boolean; agentUrl?: string | null }) {
  const inputs = Object.entries(t.inputs || {})
  return (
    <div>
      {t.text && <div><b>Текст задания:</b><pre>{t.text}</pre></div>}
      {inputs.length > 0 && <div><b>Инпуты:</b> {inputs.map(([k, v]) => `${k} = ${String(v)}`).join('; ')}</div>}
      <div><b>Результат:</b>{t.result_summary ? <pre>{t.result_summary}</pre> : <span className="opsx-muted"> пока нет</span>}</div>
      {t.error && <div><b>Ошибка:</b><pre>{t.error}</pre></div>}
      {t.taken_by && <div className="opsx-muted">взял: {t.taken_by}{t.taken_at && <>, {fmtDateTime(t.taken_at)}</>}
        {t.finished_at && <> · завершено {fmtDateTime(t.finished_at)}</>}</div>}
      {isAdmin && (
        <div>
          <b>Журнал:</b>{' '}
          {t.journal_ref ? <span className="opsx-mono">{t.journal_ref}</span> : <span className="opsx-muted">—</span>}
          {t.journal_ref && agentUrl && <> · <a href={agentUrl} target="_blank" rel="noreferrer">папка _agent ↗</a></>}
          {' · '}<b>Стоимость:</b>{' '}
          {t.cost_usd != null ? `$${t.cost_usd.toFixed(2)}` : <span className="opsx-muted">нет данных</span>}
          {(t.tokens_in != null || t.tokens_out != null) && <span className="opsx-muted"> (токены: {t.tokens_in ?? '—'} / {t.tokens_out ?? '—'})</span>}
          {t.plan_edits != null && <span className="opsx-muted"> · правок плана: {t.plan_edits}</span>}
        </div>
      )}
    </div>
  )
}

const QUARTERS = ['Q1', 'Q2', 'Q3', 'Q4']

function InputField({ spec, value, onChange }: { spec: SkillInput; value: string; onChange: (v: string) => void }) {
  const type = spec.type || 'text'
  if (type === 'month') return <input type="month" className="opsx-input" value={value} onChange={(e) => onChange(e.target.value)} />
  if (type === 'date') return <input type="date" className="opsx-input" value={value} onChange={(e) => onChange(e.target.value)} />
  if (type === 'year') return <input type="number" min={2000} max={2100} className="opsx-input" value={value} onChange={(e) => onChange(e.target.value)} placeholder="ГГГГ" />
  if (type === 'date-range') {
    const [a = '', b = ''] = value ? value.split('..') : []
    const set = (x: string, y: string) => onChange(x || y ? `${x}..${y}` : '')
    return (
      <div className="opsx-actions">
        <input type="date" className="opsx-input opsx-input-sm" value={a} onChange={(e) => set(e.target.value, b)} /> —
        <input type="date" className="opsx-input opsx-input-sm" value={b} onChange={(e) => set(a, e.target.value)} />
      </div>
    )
  }
  if (type === 'quarter') {
    const [y = '', q = ''] = value ? value.split('-') : []
    const set = (yy: string, qq: string) => onChange(yy || qq ? `${yy}-${qq}` : '')
    return (
      <div className="opsx-actions">
        <input type="number" min={2000} max={2100} className="opsx-input opsx-input-sm" placeholder="ГГГГ" value={y} onChange={(e) => set(e.target.value, q)} />
        <select className="opsx-input opsx-input-sm" value={q} onChange={(e) => set(y, e.target.value)}>
          <option value="">квартал…</option>
          {QUARTERS.map((x) => <option key={x} value={x}>{x}</option>)}
        </select>
      </div>
    )
  }
  if (type === 'choice' && Array.isArray(spec.options)) {
    return (
      <select className="opsx-input" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">—</option>
        {spec.options.map((o) => <option key={String(o)} value={String(o)}>{String(o)}</option>)}
      </select>
    )
  }
  return <input className="opsx-input" value={value} onChange={(e) => onChange(e.target.value)} />
}

// Подпись к необязательному периоду (владелец 14.12.2026): пусто — агент продолжит, где остановился.
function inputHint(spec: SkillInput): string | null {
  if (spec.required) return null
  if (spec.name === 'start_date' || spec.name === 'period') return 'оставьте пустым — агент продолжит, где остановился'
  return null
}

function LaunchModal({ api, c, isAdmin, onClose, onCreated }: {
  api: Api; c: CompanyDetail; isAdmin: boolean; onClose: () => void; onCreated: () => void
}) {
  const [skills, setSkills] = useState<OpsSkill[] | null>(null)
  const [slug, setSlug] = useState('')
  const [values, setValues] = useState<Record<string, string>>({})
  const [mode, setMode] = useState('check')
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [warnings, setWarnings] = useState<string[]>([])

  useEffect(() => { api.skills(c.id).then(setSkills).catch((e) => setError(e.message)) }, [c.id])
  const skill = useMemo(() => skills?.find((s) => s.slug === slug) || null, [skills, slug])
  const modes = useMemo(() => {
    if (!skill) return MODES
    if (isAdmin) return MODES
    const max = skill.mode_max || 'check'
    return MODES.slice(0, MODES.indexOf(max) + 1)
  }, [skill, isAdmin])

  const pick = (s: string) => {
    setSlug(s); setValues({}); setError(''); setWarnings([])
    const sk = skills?.find((x) => x.slug === s)
    const def = sk?.mode_default || 'check'
    const max = isAdmin ? 'execute' : (sk?.mode_max || 'check')
    setMode(MODES.indexOf(def) <= MODES.indexOf(max) ? def : max)
  }
  const missing = (skill?.inputs || []).filter((i) => i.required && !(values[i.name] || '').trim())

  // Этап 1 (вход в 1С человеком): вкладку 1С открываем в том же обработчике клика — иначе её заблокирует
  // браузер. Открываем пустую сразу, адрес базы подставляем, когда сервер ответил «ждёт входа»; иначе закрываем.
  const needsLogin = !!skill?.needs?.includes('1c') && !!c.onec.url
  const create = async () => {
    if (!skill) return
    const tab = needsLogin ? window.open('', '_blank') : null
    setBusy(true); setError('')
    try {
      const inputs: Record<string, string> = {}
      for (const i of skill.inputs) if ((values[i.name] || '').trim()) inputs[i.name] = values[i.name].trim()
      const r = await api.createTask(c.id, { skill_slug: skill.slug, inputs, mode, text: text.trim() || undefined })
      if (tab) {
        if (r.task.status === 'awaiting_login' && c.onec.url) {
          tab.opener = null
          tab.location.href = c.onec.url
        } else tab.close()   // база занята — вкладку откроет баннер, когда подойдёт очередь
      }
      notifyTasksChanged()
      if (r.warnings?.length) setWarnings(r.warnings)
      onCreated()
      if (!r.warnings?.length) onClose()
    } catch (e: any) {
      tab?.close()
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="opsx-modal-back" onClick={(e) => { if (e.target === e.currentTarget && !busy) onClose() }}>
      <div className="opsx-modal" role="dialog" aria-modal="true">
        <h2>Запустить операцию — {c.name}</h2>
        {error && <div className="opsx-alert opsx-alert-err">{error}</div>}
        {warnings.length > 0 && (
          <div className="opsx-alert opsx-alert-warn">
            Задание поставлено в очередь. Предупреждения:<ul>{warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
            <button className="opsx-btn" onClick={onClose}>Закрыть</button>
          </div>
        )}
        {!skills ? <div className="opsx-muted">Загрузка скиллов…</div> : skills.length === 0 ? (
          <div className="opsx-muted">Нет скиллов, доступных для этой компании{isAdmin ? '' : ' (администратор открывает их в «Служебном»)'}.</div>
        ) : (
          <>
            <label className="opsx-field">Скилл
              <select className="opsx-input" value={slug} onChange={(e) => pick(e.target.value)} autoFocus>
                <option value="">выберите…</option>
                {skills.map((s) => <option key={s.slug} value={s.slug}>{s.title || s.slug} ({s.slug})</option>)}
              </select>
              {skill?.description && <div className="opsx-skill-desc">{skill.description}</div>}
              {needsLogin && <span className="opsx-hint">откроется вкладка 1С: войдите сами (пароль агенту не передаётся) и нажмите «Готово» на полосе вверху сайта</span>}
              {skill && skill.depends_on.length > 0 && <span className="opsx-hint">зависит от: {skill.depends_on.join(', ')}</span>}
            </label>
            {skill && skill.inputs.map((i) => (
              <label key={i.name} className="opsx-field">
                <span>{i.label || i.name}{i.required ? ' *' : ''}</span>
                <InputField spec={i} value={values[i.name] || ''} onChange={(v) => setValues({ ...values, [i.name]: v })} />
                {inputHint(i) && <span className="opsx-hint">{inputHint(i)}</span>}
              </label>
            ))}
            {skill && (
              <label className="opsx-field">Режим
                <select className="opsx-input" value={mode} onChange={(e) => setMode(e.target.value)}>
                  {modes.map((m) => <option key={m} value={m}>{MODE_LABEL[m]} ({m})</option>)}
                </select>
                {!isAdmin && <span className="opsx-hint">сотруднику — не выше режима манифеста</span>}
              </label>
            )}
            {skill && (
              <label className="opsx-field">Текст задания
                <textarea className="opsx-input opsx-textarea" rows={3} value={text} onChange={(e) => setText(e.target.value)}
                  placeholder="Что важно агенту знать (необязательно)" />
              </label>
            )}
          </>
        )}
        <div className="opsx-actions">
          <button className="opsx-btn opsx-btn-primary" disabled={!skill || busy || missing.length > 0 || warnings.length > 0} onClick={create}>
            {busy ? 'Создаём…' : 'Создать'}
          </button>
          <button className="opsx-btn" disabled={busy} onClick={onClose}>Отмена</button>
          {skill && missing.length > 0 && <span className="opsx-hint">не заполнено: {missing.map((m) => m.label || m.name).join(', ')}</span>}
        </div>
      </div>
    </div>
  )
}

export default function OperationsBlock({ api, c, isAdmin }: { api: Api; c: CompanyDetail; isAdmin: boolean }) {
  const [tasks, setTasks] = useState<OpsTask[] | null>(null)
  const [open, setOpen] = useState<number | null>(null)
  const [modal, setModal] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<number | null>(null)

  const load = () => api.companyTasks(c.id).then((x) => { setTasks(x); setError('') }).catch((e) => setError(e.message))
  useEffect(() => { load() }, [c.id])
  // обновление каждые 30 с, пока есть незавершённые задания
  const active = (tasks || []).some((t) => !TASK_FINAL.includes(t.status))
  useEffect(() => {
    if (!active) return
    const h = setInterval(load, 30000)
    return () => clearInterval(h)
  }, [active, c.id])

  const cancel = async (t: OpsTask) => {
    setBusy(t.id); setError('')
    try { await api.cancelTask(t.id); await load(); notifyTasksChanged() } catch (e: any) { setError(e.message) } finally { setBusy(null) }
  }
  const canLaunch = c.active && !c.missing_in_repo

  return (
    <section className="opsx-card">
      <div className="opsx-block-head">
        <h2>Операции</h2>
        <button className="opsx-btn opsx-btn-primary" disabled={!canLaunch} title={canLaunch ? '' : 'компания в архиве'}
          onClick={() => setModal(true)}>Запустить операцию</button>
      </div>
      {error && <div className="opsx-alert opsx-alert-err">{error}</div>}
      {tasks && tasks.length === 0 && <div className="opsx-muted">Заданий по компании ещё не было.</div>}
      {tasks && tasks.length > 0 && (
        <div className="opsx-table-wrap">
          <table className="opsx-table opsx-table-compact">
            <thead><tr><th>Скилл</th><th>Период</th><th>Режим</th><th>Статус</th><th>Кто</th><th>Когда</th><th></th></tr></thead>
            <tbody>
              {tasks.map((t) => (
                <Fragment key={t.id}>
                  <tr className={'opsx-task-row' + (t.status === 'waiting_approval' ? ' opsx-task-wait' : '')}
                    onClick={() => setOpen(open === t.id ? null : t.id)}>
                    <td><span className="opsx-mono">{t.skill_slug}</span> <span className="opsx-muted">#{t.id}</span></td>
                    <td><TaskPeriod t={t} /></td>
                    <td>{MODE_LABEL[t.mode] || t.mode}</td>
                    <td><TaskStatus t={t} /></td>
                    <td>{t.created_by || '—'}</td>
                    <td>{fmtDateTime(t.requested_at)}</td>
                    <td onClick={(e) => e.stopPropagation()}>
                      {['queued', 'awaiting_login', 'login_done'].includes(t.status) && !t.taken_at && (
                        <button className="opsx-link opsx-link-inline" disabled={busy === t.id} onClick={() => cancel(t)}>Отменить</button>
                      )}
                    </td>
                  </tr>
                  {open === t.id && (
                    <tr className="opsx-task-detail"><td colSpan={7}><TaskDetail t={t} isAdmin={isAdmin} agentUrl={c.drive.agent_url} /></td></tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {modal && <LaunchModal api={api} c={c} isAdmin={isAdmin} onClose={() => setModal(false)} onCreated={load} />}
    </section>
  )
}
