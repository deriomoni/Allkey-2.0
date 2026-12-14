import { Fragment, useEffect, useState } from 'react'
import { Api, MODE_LABEL, OpsSkill, OpsTask, SkillSyncResult, TASK_FINAL, TASK_STATUS } from './api'
import { fmtDateTime } from './CardParts'
import { TaskDetail, TaskPeriod, TaskStatus } from './OperationsBlock'

// «Служебное» (admin), B-lite.3: скиллы из ops_skills (манифесты и SKILL.md через UI не редактируются —
// только переключатель «доступен сотрудникам» и синхронизация) и очередь заданий по всем компаниям.

export function SkillsAdmin({ api }: { api: Api }) {
  const [items, setItems] = useState<OpsSkill[] | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [sync, setSync] = useState<SkillSyncResult | null>(null)

  const load = () => api.skills().then(setItems).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])

  const toggle = async (s: OpsSkill) => {
    setBusy(s.slug); setError('')
    try { await api.skillStaffEnabled(s.slug, !s.enabled_for_staff); await load() } catch (e: any) { setError(e.message) } finally { setBusy(null) }
  }
  const runSync = async () => {
    setBusy('__sync'); setError(''); setSync(null)
    try { setSync(await api.skillsSync()); await load() } catch (e: any) { setError(e.message) } finally { setBusy(null) }
  }

  return (
    <div className="opsx-card">
      <div className="opsx-block-head">
        <h2>Скиллы</h2>
        <button className="opsx-btn opsx-btn-primary" disabled={busy === '__sync'} onClick={runSync}>
          {busy === '__sync' ? 'Синхронизация…' : 'Синхронизировать скиллы'}
        </button>
      </div>
      <div className="opsx-muted opsx-service-text">
        Манифесты <span className="opsx-mono">skills/*/manifest.yaml</span> из allkey-ops (подсказка — description из шапки SKILL.md).
        Через сайт не редактируются. Сотрудник видит скилл, только если он ему открыт.
      </div>
      {error && <div className="opsx-alert opsx-alert-err opsx-service-gap">{error}</div>}
      {sync && (
        <div className={'opsx-alert opsx-service-gap ' + (sync.ok ? 'opsx-alert-ok' : 'opsx-alert-err')}>
          {sync.ok
            ? <>Синхронизировано {sync.total}: новых {sync.created}, изменено {sync.updated}, без изменений {sync.unchanged}
              {sync.missing_in_repo > 0 && <>, пропали из репозитория {sync.missing_in_repo}</>}
              {sync.invalid > 0 && <>, битых манифестов {sync.invalid}</>}.</>
            : <>Синхронизация не выполнена: {sync.error}</>}
        </div>
      )}
      {items && (
        <div className="opsx-table-wrap opsx-service-gap">
          <table className="opsx-table opsx-table-compact">
            <thead><tr><th>Скилл</th><th>Название</th><th>Версия</th><th>Статус</th><th>Режим</th><th>Доступен сотрудникам</th></tr></thead>
            <tbody>
              {items.map((s) => (
                <tr key={s.slug} className={s.missing_in_repo ? 'opsx-row-hidden' : ''}>
                  <td className="opsx-mono">{s.slug}{s.missing_in_repo && <div className="opsx-sub">нет в репозитории</div>}</td>
                  <td>{s.title || '—'}{s.description && <div className="opsx-sub" title={s.description}>{s.description.length > 120 ? s.description.slice(0, 120) + '…' : s.description}</div>}</td>
                  <td>{s.version || '—'}</td>
                  <td>{s.status || '—'}</td>
                  <td>{s.mode_default ? MODE_LABEL[s.mode_default] || s.mode_default : '—'}</td>
                  <td>
                    <button type="button" role="switch" aria-checked={s.enabled_for_staff} disabled={busy === s.slug}
                      className={`opsx-switch ${s.enabled_for_staff ? 'opsx-switch-on' : ''}`} onClick={() => toggle(s)}>
                      <span className="opsx-switch-knob" />
                    </button>
                    {busy === s.slug && <span className="opsx-muted opsx-switch-note">сохраняем…</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

const FILTERS: { key: string; label: string }[] = [
  { key: 'queued,taken,running,waiting_approval', label: 'незавершённые' },
  { key: 'waiting_approval', label: TASK_STATUS.waiting_approval },
  { key: 'queued', label: TASK_STATUS.queued },
  { key: 'taken,running', label: 'в работе' },
  { key: 'done', label: TASK_STATUS.done },
  { key: 'failed', label: TASK_STATUS.failed },
  { key: 'cancelled', label: TASK_STATUS.cancelled },
  { key: '', label: 'все' },
]

export function TasksQueue({ api }: { api: Api }) {
  const [filter, setFilter] = useState(FILTERS[0].key)
  const [items, setItems] = useState<OpsTask[] | null>(null)
  const [error, setError] = useState('')
  const [open, setOpen] = useState<number | null>(null)

  const load = () => api.allTasks(filter || undefined).then((x) => { setItems(x); setError('') }).catch((e) => setError(e.message))
  useEffect(() => { setItems(null); load() }, [filter])
  const active = (items || []).some((t) => !TASK_FINAL.includes(t.status))
  useEffect(() => {
    if (!active) return
    const h = setInterval(load, 30000)
    return () => clearInterval(h)
  }, [active, filter])

  return (
    <div className="opsx-card">
      <div className="opsx-block-head">
        <h2>Очередь заданий (все компании)</h2>
        <select className="opsx-input opsx-input-sm" value={filter} onChange={(e) => setFilter(e.target.value)}>
          {FILTERS.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}
        </select>
      </div>
      {error && <div className="opsx-alert opsx-alert-err opsx-service-gap">{error}</div>}
      {items && items.length === 0 && <div className="opsx-muted opsx-service-gap">Заданий нет.</div>}
      {items && items.length > 0 && (
        <div className="opsx-table-wrap opsx-service-gap">
          <table className="opsx-table opsx-table-compact">
            <thead><tr><th>Компания</th><th>Скилл</th><th>Период</th><th>Режим</th><th>Статус</th><th>Кто</th><th>Когда</th></tr></thead>
            <tbody>
              {items.map((t) => (
                <Fragment key={t.id}>
                  <tr className={'opsx-task-row' + (t.status === 'waiting_approval' ? ' opsx-task-wait' : '')}
                    onClick={() => setOpen(open === t.id ? null : t.id)}>
                    <td>{t.name || t.slug}</td>
                    <td><span className="opsx-mono">{t.skill_slug}</span> <span className="opsx-muted">#{t.id}</span></td>
                    <td><TaskPeriod t={t} /></td>
                    <td>{MODE_LABEL[t.mode] || t.mode}</td>
                    <td><TaskStatus t={t} /></td>
                    <td>{t.created_by || '—'}</td>
                    <td>{fmtDateTime(t.requested_at)}</td>
                  </tr>
                  {open === t.id && <tr className="opsx-task-detail"><td colSpan={7}><TaskDetail t={t} isAdmin /></td></tr>}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
