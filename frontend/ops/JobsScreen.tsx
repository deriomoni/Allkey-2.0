import { Fragment, useEffect, useMemo, useState } from 'react'
import { Api, JobCompany, MODE_LABEL, notifyTasksChanged, OpsSkill, OpsTask, TASK_FINAL, TASKS_CHANGED } from './api'
import { fmtDateTime } from './CardParts'
import { InputField, inputHint, TaskDetail, TaskPeriod, TaskStatus } from './OperationsBlock'

// Экран «Задания» (allkey-ops docs/tz-ops-browser-sessions.md, «Интерфейс для сотрудников»): свои компании
// (ответственный или явный доступ), только открытые сотрудникам скиллы, период и поля формы — без свободного
// текста агенту. Режим — по манифесту (сотруднику не выше «план», проверяет сервер). Статусы и итоги своих
// заданий; администратор видит все. Вход в 1С — по баннеру вверху сайта.

function LaunchForm({ api, companies, isAdmin, onCreated }: {
  api: Api; companies: JobCompany[]; isAdmin: boolean; onCreated: () => void
}) {
  const [companyId, setCompanyId] = useState<number | ''>('')
  const [skills, setSkills] = useState<OpsSkill[] | null>(null)
  const [slug, setSlug] = useState('')
  const [values, setValues] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    setSkills(null); setSlug(''); setValues({})
    if (companyId) api.skills(companyId).then(setSkills).catch((e) => setError(e.message))
  }, [companyId])
  const skill = useMemo(() => skills?.find((s) => s.slug === slug) || null, [skills, slug])
  const company = companies.find((c) => c.id === companyId)
  const missing = (skill?.inputs || []).filter((i) => i.required && !(values[i.name] || '').trim())
  const mode = skill ? (isAdmin ? skill.mode_default || 'check' : skill.mode_max || 'check') : ''

  const create = async () => {
    if (!skill || !companyId) return
    setBusy(true); setError(''); setNotice('')
    try {
      const inputs: Record<string, string> = {}
      for (const i of skill.inputs) if ((values[i.name] || '').trim()) inputs[i.name] = values[i.name].trim()
      const r = await api.createJob({ company_id: companyId, skill_slug: skill.slug, inputs })
      setNotice(r.task.status === 'awaiting_login'
        ? `Задание #${r.task.id} создано и ждёт входа в 1С — смотрите полосу вверху страницы.`
        : r.task.status === 'queued' && r.task.login_flow
          ? `Задание #${r.task.id} в очереди: база 1С занята другой операцией.`
          : `Задание #${r.task.id} поставлено в очередь.`)
      setSlug(''); setValues({})
      notifyTasksChanged()
      onCreated()
    } catch (e: any) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="opsx-card">
      <h2>Новое задание</h2>
      {error && <div className="opsx-alert opsx-alert-err">{error}</div>}
      {notice && <div className="opsx-alert opsx-alert-ok">{notice}</div>}
      {companies.length === 0 ? (
        <div className="opsx-muted">
          За вами пока не закреплено ни одной компании. Компании появляются здесь, когда вы указаны ответственным
          в карточке или администратор открыл вам доступ.
        </div>
      ) : (
        <>
          <label className="opsx-field">Компания
            <select className="opsx-input" value={companyId} onChange={(e) => { setCompanyId(Number(e.target.value) || ''); setError(''); setNotice('') }}>
              <option value="">выберите…</option>
              {companies.map((c) => <option key={c.id} value={c.id}>{c.name}{c.bin ? ` (${c.bin})` : ''}</option>)}
            </select>
          </label>
          {companyId !== '' && (
            !skills ? <div className="opsx-muted">Загрузка…</div> : skills.length === 0 ? (
              <div className="opsx-muted">Для этой компании нет открытых вам операций.</div>
            ) : (
              <label className="opsx-field">Операция
                <select className="opsx-input" value={slug} onChange={(e) => { setSlug(e.target.value); setValues({}) }}>
                  <option value="">выберите…</option>
                  {skills.map((s) => <option key={s.slug} value={s.slug}>{s.title || s.slug}</option>)}
                </select>
                {skill?.description && <div className="opsx-skill-desc">{skill.description}</div>}
              </label>
            )
          )}
          {skill && skill.inputs.map((i) => (
            <label key={i.name} className="opsx-field">
              <span>{i.label || i.name}{i.required ? ' *' : ''}</span>
              <InputField spec={i} value={values[i.name] || ''} onChange={(v) => setValues({ ...values, [i.name]: v })} />
              {inputHint(i) && <span className="opsx-hint">{inputHint(i)}</span>}
            </label>
          ))}
          {skill && (
            <div className="opsx-hint opsx-mb">
              Режим: {MODE_LABEL[mode] || mode}.
              {skill.needs?.includes('1c') && company?.has_onec &&
                ' В соседней вкладке Chrome откроется 1С — она в группе вкладок «Claude». Авторизуйтесь в ней сами (пароль агенту не передаётся), затем вернитесь на эту страницу и нажмите «Готово» на полосе вверху — после этого агент начнёт выполнение.'}
            </div>
          )}
          <div className="opsx-actions">
            <button className="opsx-btn opsx-btn-primary" disabled={!skill || busy || missing.length > 0} onClick={create}>
              {busy ? 'Создаём…' : 'Запустить'}
            </button>
            {skill && missing.length > 0 && <span className="opsx-hint">не заполнено: {missing.map((m) => m.label || m.name).join(', ')}</span>}
          </div>
        </>
      )}
    </section>
  )
}

export default function JobsScreen({ api }: { api: Api }) {
  const [isAdmin, setIsAdmin] = useState(false)
  const [companies, setCompanies] = useState<JobCompany[] | null>(null)
  const [tasks, setTasks] = useState<OpsTask[] | null>(null)
  const [open, setOpen] = useState<number | null>(null)
  const [busy, setBusy] = useState<number | null>(null)
  const [error, setError] = useState('')

  const load = () => api.jobs().then((x) => { setTasks(x); setError('') }).catch((e) => setError(e.message))
  useEffect(() => {
    api.me().then((m) => setIsAdmin(m.role === 'admin')).catch(() => {})
    api.jobCompanies().then(setCompanies).catch((e) => setError(e.message))
    load()
    const on = () => load()
    window.addEventListener(TASKS_CHANGED, on)
    return () => window.removeEventListener(TASKS_CHANGED, on)
  }, [])
  const active = (tasks || []).some((t) => !TASK_FINAL.includes(t.status))
  useEffect(() => {
    if (!active) return
    const h = setInterval(load, 10000)
    return () => clearInterval(h)
  }, [active])

  const cancel = async (t: OpsTask) => {
    setBusy(t.id); setError('')
    try { await api.cancelTask(t.id); await load(); notifyTasksChanged() } catch (e: any) { setError(e.message) } finally { setBusy(null) }
  }

  return (
    <div>
      <h1>Задания</h1>
      {error && <div className="opsx-alert opsx-alert-err">{error}</div>}
      {companies && <LaunchForm api={api} companies={companies} isAdmin={isAdmin} onCreated={load} />}
      <section className="opsx-card">
        <h2>{isAdmin ? 'Все задания' : 'Мои задания'}</h2>
        {tasks && tasks.length === 0 && <div className="opsx-muted">Заданий пока не было.</div>}
        {tasks && tasks.length > 0 && (
          <div className="opsx-table-wrap">
            <table className="opsx-table opsx-table-compact">
              <thead><tr><th>Компания</th><th>Операция</th><th>Период</th><th>Статус</th>{isAdmin && <th>Кто</th>}<th>Когда</th><th></th></tr></thead>
              <tbody>
                {tasks.map((t) => (
                  <Fragment key={t.id}>
                    <tr className={'opsx-task-row' + (['waiting_approval', 'awaiting_login'].includes(t.status) ? ' opsx-task-wait' : '')}
                      onClick={() => setOpen(open === t.id ? null : t.id)}>
                      <td>{t.name || t.slug}</td>
                      <td><span className="opsx-mono">{t.skill_slug}</span> <span className="opsx-muted">#{t.id}</span></td>
                      <td><TaskPeriod t={t} /></td>
                      <td><TaskStatus t={t} /></td>
                      {isAdmin && <td>{t.created_by || '—'}</td>}
                      <td>{fmtDateTime(t.requested_at)}</td>
                      <td onClick={(e) => e.stopPropagation()}>
                        {['queued', 'awaiting_login', 'login_done'].includes(t.status) && !t.taken_at && (
                          <button className="opsx-link opsx-link-inline" disabled={busy === t.id} onClick={() => cancel(t)}>Отменить</button>
                        )}
                      </td>
                    </tr>
                    {open === t.id && (
                      <tr className="opsx-task-detail"><td colSpan={isAdmin ? 7 : 6}><TaskDetail t={t} isAdmin={isAdmin} /></td></tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
