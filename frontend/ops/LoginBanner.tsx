import { useEffect, useState } from 'react'
import { Api, OpsBanner, TASK_FINAL, TASK_STATUS, TASKS_CHANGED } from './api'
import BrowserScreen from './BrowserScreen'

// Этап 1 (allkey-ops docs/tz-ops-browser-sessions.md, владелец 17.12.2026): полоса над любой страницей сайта —
// операции автора, где человек сам входит в 1С. Не исчезает сама и переживает перезагрузку: состояние — с сервера
// (GET /my/banners). Пароль сюда не попадает: из карточки — только публичный «логин агента» для подсказки.

const POLL_ACTIVE = 5000      // есть операции в работе
const POLL_IDLE = 30000

function minutesLeft(iso?: string | null): number | null {
  if (!iso) return null
  return Math.max(0, Math.ceil((new Date(iso).getTime() - Date.now()) / 60000))
}

function Line({ b }: { b: OpsBanner }) {
  const op = <>Операция <b>{b.skill_title || b.skill_slug}</b> #{b.id} по <b>{b.name}</b></>
  switch (b.status) {
    case 'awaiting_login': {
      const left = minutesLeft(b.login_deadline)
      if (b.run_on === 'server') return (
        <>
          {op} ждёт входа. {b.tab_opened_at
            ? <>Ниже — браузер на сервере: войдите в 1С{b.onec_login && <> (логин: <b>{b.onec_login}</b>)</>} и нажмите «Готово». Агент подключится только после этого.</>
            : <>Запускаем браузер на сервере…</>}
          {left != null && b.tab_opened_at && <span className="opsx-lb-sub"> Осталось {left} мин.</span>}
          {b.status_note && <div className="opsx-lb-sub">{b.status_note}</div>}
        </>
      )
      if (!b.tab_opened_at) return (
        <>
          {op} ждёт входа. Сейчас в соседней вкладке Chrome откроется 1С — она будет в группе вкладок «Claude»…
          {left != null && <span className="opsx-lb-sub"> Если вкладка не появится за {left} мин. — слушатель не запущен.</span>}
          {b.status_note && <div className="opsx-lb-sub">{b.status_note}</div>}
        </>
      )
      return (
        <>
          {op} ждёт входа. В соседней вкладке Chrome открыта 1С (группа вкладок «Claude») — авторизуйтесь в ней
          {b.onec_login && <> (логин: <b>{b.onec_login}</b>)</>}. Затем вернитесь на эту страницу и нажмите «Готово» —
          после этого агент начнёт выполнение. Вкладку 1С не закрывайте и не вытаскивайте из группы «Claude».
          {left != null && <span className="opsx-lb-sub"> Осталось {left} мин.</span>}
          {b.status_note && <div className="opsx-lb-sub">{b.status_note}</div>}
        </>
      )
    }
    case 'queued':
      return <>{op} в очереди: база 1С занята{b.base_busy_by ? <> операцией #{b.base_busy_by}</> : null}. Начнётся после неё — тогда понадобится вход.</>
    case 'login_done':
      return <>{op}: вход отмечен, ждём агента. Вкладку 1С не закрывайте.</>
    case 'taken':
      return <>{op}: агент проверяет вход в 1С.</>
    case 'running':
      if (b.run_on === 'server') return <>{op}: агент работает{b.browser?.control === 'paused' ? <> — <b>на паузе</b></> : b.browser?.control === 'human' ? <> — <b>управляете вы</b></> : null}.{b.status_note && <div className="opsx-lb-sub">{b.status_note}</div>}</>
      return <>{op}: агент выполняет операцию. Вкладку 1С не закрывайте.{b.status_note && <div className="opsx-lb-sub">{b.status_note}</div>}</>
    case 'waiting_approval':
      return (
        <>
          {op}: агент остановился и ждёт подтверждения{b.status_note ? <> — {b.status_note}</> : null}.
          {b.approved_at && <span className="opsx-lb-sub"> Подтверждено, агент продолжит.</span>}
        </>
      )
    default:
      return (
        <>
          {op} завершена: <b>{TASK_STATUS[b.status] || b.status}</b>.
          {(b.result_summary || b.error || b.status_note) && (
            <div className="opsx-lb-sub">{(b.result_summary || b.error || b.status_note || '').slice(0, 300)}</div>
          )}
        </>
      )
  }
}

export default function LoginBanner({ api, basePath }: { api: Api; basePath: string }) {
  const [items, setItems] = useState<OpsBanner[]>([])
  const [busy, setBusy] = useState<number | null>(null)
  const [error, setError] = useState('')

  const load = () => api.myBanners().then((x) => setItems(x)).catch(() => { /* баннер не мешает странице */ })
  useEffect(() => {
    load()
    const on = () => load()
    window.addEventListener(TASKS_CHANGED, on)
    window.addEventListener('focus', on)
    return () => { window.removeEventListener(TASKS_CHANGED, on); window.removeEventListener('focus', on) }
  }, [])
  const active = items.some((b) => !TASK_FINAL.includes(b.status))
  useEffect(() => {
    const h = setInterval(load, active ? POLL_ACTIVE : POLL_IDLE)
    return () => clearInterval(h)
  }, [active])

  const act = async (id: number, fn: () => Promise<unknown>) => {
    setBusy(id); setError('')
    try { await fn(); await load(); window.dispatchEvent(new Event(TASKS_CHANGED)) } catch (e: any) { setError(e.message); load() } finally { setBusy(null) }
  }

  if (!items.length) return null
  return (
    <div className="opsx-lb-wrap">
      {error && <div className="opsx-lb opsx-lb-err">{error}</div>}
      {items.map((b) => {
        const final = TASK_FINAL.includes(b.status)
        const tone = b.status === 'awaiting_login' ? 'wait' : b.status === 'waiting_approval' ? 'wait'
          : b.status === 'done' ? 'ok' : final ? 'bad' : 'info'
        return (
          <div key={b.id} className={`opsx-lb opsx-lb-${tone}`} role="status">
            <div className="opsx-lb-text"><Line b={b} /></div>
            <div className="opsx-lb-actions">
              {b.status === 'awaiting_login' && <>
                <button className="opsx-btn opsx-btn-primary opsx-btn-sm" disabled={busy === b.id}
                  onClick={() => act(b.id, () => api.loginDone(b.id))}>Готово</button>
              </>}
              {b.status === 'waiting_approval' && !b.approved_at && (
                <button className="opsx-btn opsx-btn-primary opsx-btn-sm" disabled={busy === b.id}
                  onClick={() => act(b.id, () => api.approveTask(b.id))}>Подтвердить</button>
              )}
              {b.run_on === 'server' && b.status === 'running' && b.browser && <>
                {b.browser.control === 'agent' && <button className="opsx-btn opsx-btn-sm" disabled={busy === b.id}
                  onClick={() => act(b.id, () => api.taskControl(b.id, 'paused'))}>Пауза</button>}
                {b.browser.control !== 'human' && <button className="opsx-btn opsx-btn-sm" disabled={busy === b.id}
                  onClick={() => act(b.id, () => api.taskControl(b.id, 'human'))}>Забрать управление</button>}
                {b.browser.control !== 'agent' && <button className="opsx-btn opsx-btn-primary opsx-btn-sm" disabled={busy === b.id}
                  onClick={() => act(b.id, () => api.taskControl(b.id, 'agent'))}>Вернуть агенту</button>}
              </>}
              {['queued', 'awaiting_login', 'login_done'].includes(b.status) && (
                <button className="opsx-btn opsx-btn-sm" disabled={busy === b.id}
                  onClick={() => act(b.id, () => api.cancelTask(b.id))}>Отмена</button>
              )}
              {final && <>
                <a className="opsx-btn opsx-btn-sm" href={`${basePath}?c=${b.company_id}`}>Отчёт</a>
                <button className="opsx-btn opsx-btn-sm" disabled={busy === b.id}
                  onClick={() => act(b.id, () => api.dismissBanner(b.id))}>Закрыть</button>
              </>}
            </div>
            {b.run_on === 'server' && b.tab_opened_at && ['awaiting_login', 'login_done', 'taken', 'running', 'waiting_approval'].includes(b.status) && (
              <BrowserScreen api={api} taskId={b.id} modeKey={`${b.status}:${b.browser?.control || ''}`} />
            )}
          </div>
        )
      })}
    </div>
  )
}
