import { useEffect, useState } from 'react'
import { Api } from './api'

// Этап 2: экран серверного браузера в странице сайта. Ссылка одноразовая (бэкенд подписывает, browserd проверяет),
// поэтому при смене режима (вход → наблюдение → «Забрать управление») берём новую. Пока работает агент, ввод
// с клавиатуры и мыши до браузера не доходит — режим watch режет его на стороне browserd, не здесь.
export default function BrowserScreen({ api, taskId, modeKey }: { api: Api; taskId: number; modeKey: string }) {
  const [url, setUrl] = useState('')
  const [mode, setMode] = useState<'input' | 'watch'>('watch')
  const [error, setError] = useState('')
  useEffect(() => {
    let off = false
    api.taskViewer(taskId)
      .then((v) => { if (!off) { setUrl(v.url); setMode(v.mode); setError('') } })
      .catch((e) => { if (!off) setError(e.message) })
    return () => { off = true }
  }, [taskId, modeKey])
  if (error) return <div className="opsx-lb-sub">Экран недоступен: {error}</div>
  if (!url) return <div className="opsx-lb-sub">Подключаем экран…</div>
  return (
    <div className="opsx-bscreen">
      <div className="opsx-lb-sub">{mode === 'input' ? 'Управляете вы' : 'Только просмотр — управляет агент'}</div>
      <iframe key={url} src={url} title="Браузер на сервере" className="opsx-bscreen-frame"
        allow="clipboard-read; clipboard-write" referrerPolicy="no-referrer" />
    </div>
  )
}
