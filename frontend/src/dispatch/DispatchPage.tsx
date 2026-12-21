import { FullscreenExitOutlined, FullscreenOutlined, LogoutOutlined, PlusCircleFilled, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { useQueryClient } from '@tanstack/react-query'
import { Modal } from 'antd'
import { useEffect, useState } from 'react'
import { ChooseRoute, People, Resume, Start, type Panel } from './Actions'
import { DispatchAudit, DispatchReport } from './DispatchReport'
import { beijingTime, customers, steps } from './format'
import { ProductCard } from './ProductCard'
import { ProductList, Queue } from './Queue'
import { RecordEditor } from './RecordEditor'
import { Records } from './Records'
import { denied, loginError, useDispatch } from './useDispatch'
import type { CustomerFilter, Source } from './types'
import './dispatch.css'

interface Props {
  manager: boolean
  readOnly: boolean
  onLogout?: () => Promise<void>
  onBrowse?: () => void
}

const screens = {
  manual: '现场派工', machine: '品检机', records: '最近记录', recovery: '去向与恢复', report: '时效与良率', audit: '操作留痕',
}
const titles = { route: '选下一步', temporary: '选返工产品', start: '确认安排', resume: '确认加班', edit: '更正记录', void: '撤回这条记录？', restore: '恢复这条记录？', logout: '退出登录？' }

// A pause or finish can fail several screens below the inline alert.
function revealRetry(node: HTMLDivElement | null) {
  node?.scrollIntoView?.({ block: 'nearest' })
}

function FullScreen() {
  const [full, setFull] = useState(!!document.fullscreenElement)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const update = () => setFull(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', update)
    return () => document.removeEventListener('fullscreenchange', update)
  }, [])
  if (!document.fullscreenEnabled) return null
  if (failed) return <small>此浏览器无法全屏</small>
  return <button onClick={async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await document.documentElement.requestFullscreen()
    } catch { setFailed(true) }
  }}>{full ? <><FullscreenExitOutlined />退出全屏</> : <><FullscreenOutlined />全屏</>}</button>
}

export default function DispatchPage({ manager, readOnly, onLogout, onBrowse }: Props) {
  const [screen, setScreen] = useState<keyof typeof screens>('manual')
  const [customer, setCustomer] = useState<CustomerFilter>('AC')
  const [selected, setSelected] = useState<number>()
  const [latest, setLatest] = useState<number[]>([])
  const [panel, setPanel] = useState<Panel>()
  const [logoutError, setLogoutError] = useState(false)
  const client = useQueryClient()
  const { query, send, busy, error, notice, clear, uncertain, retry, retrying, retryCount, retryError, recover } = useDispatch(manager, readOnly, (result, action, board) => {
    const source = board?.sources.find(s => s.key === result.source_key)
    if (action === 'finish' || action === 'pause' || action === 'void') {
      // Leave the other workers' forms mounted, including any unsubmitted counts.
      setLatest(ids => ids.filter(id => id !== result.log_id))
    } else {
      setLatest(result.log_ids ?? (result.log_id == null ? [] : [result.log_id]))
    }
    const choose = (action === 'finish' || action === 'route') && result.stage === 'CHOOSE'
    setPanel(choose && source?.stage === 'CHOOSE' ? { kind: 'route', source } : undefined)
    setSelected(undefined)
  })
  function open(next?: Panel) {
    clear()
    setPanel(next)
  }
  const board = query.data
  const refresh = () => void client.invalidateQueries({ queryKey: ['dispatch'] })
  const browse = onBrowse && <button onClick={onBrowse} disabled={busy || !!uncertain}><SearchOutlined />查资料</button>
  const retryAlert = uncertain && <div role="alert" className="dp-alert" ref={revealRetry}>
    <div>网络中断，结果还没确认。请核对刚才的操作，不要重复派工。
      {retryError && <div>{retryError}</div>}
    </div>
    <div className="dp-tools">
      <button disabled={busy || readOnly} onClick={retry}>
        {retrying ? `重试中…（第 ${retryCount} 次）` : '用原请求重试'}
      </button>
      <button disabled={busy} onClick={async () => {
        // A refreshed board may have different versions from the open form.
        if (await recover()) setPanel(undefined)
      }}>{busy && !retrying ? '刷新核对中…' : '刷新核对 / 退出重试'}</button>
    </div>
  </div>
  if (denied(query.error) || !board) {
    const reason = denied(query.error) ? loginError : query.error?.message
    return <div className="dp dp-stack">
      <h1>品检派工</h1>
      {retryAlert}
      {reason && reason !== retryError && <p role="alert">{reason}</p>}
      {!uncertain && (query.error ? <button onClick={refresh}>重新读取</button> : <p>正在读取派工…</p>)}
      {browse}
      {onLogout && <button disabled={busy} onClick={() => void onLogout()}>退出登录</button>}
    </div>
  }
  const machine = manager && screen === 'machine'
  const inScope = (s: Source) => customer === 'AC' ? s.customer === 'A' || s.customer === 'C' : s.customer === customer
  const sources = board.sources.filter(inScope)
  const visible = board.logs.filter(log => manager || log.process !== 'MACHINE')
  const logs = visible.filter(log => inScope(log.source))
  const working = visible.filter(log => log.status === 'ACTIVE')
  const active = working.filter(log => inScope(log.source))
  const current = active.filter(log => machine ? log.process === 'MACHINE' :
    log.process !== 'MACHINE' && (selected ? log.employee_id === selected : latest.includes(log.id)))
  // Only the server can distinguish an outstanding pause from a segment already continued.
  const runningKeys = new Set(current.map(log => log.source.key))
  const pausedMachines = machine ? logs.filter(log => log.machine_pending && log.process === 'MACHINE'
    && log.status === 'PAUSED' && log.source.stage === 'MACHINE' && !log.source.archived && !runningKeys.has(log.source.key)) : []
  const pausedManual = logs.filter(log => log.pause_pending && log.process !== 'MACHINE' && log.status === 'PAUSED'
    && !log.temporary && !log.source.archived && !log.pause_superseded
    && !active.some(work => !work.temporary && work.employee_id === log.employee_id
      && work.source.key === log.source.key && work.process === log.process))
  const paused = machine ? pausedMachines : pausedManual
  const occupied = new Set([...runningKeys, ...pausedMachines.map(log => log.source.key)])
  const waiting = machine ? sources.filter(s => !occupied.has(s.key)) : sources
  const chosen = board.employees.find(e => e.id === selected)
  const shared = { board, manager, send, open, readOnly }
  const refreshError = !uncertain && (query.error || query.isPaused) && <div className="dp-alert" role="alert">刷新失败，显示上次读取结果。请联网后刷新再操作。</div>
  const feedback = uncertain ? retryAlert
    : error ? <div role="alert" className="dp-alert">{error}</div>
    : busy ? <div role="status" className="dp-success">正在保存…</div>
    : notice && <div role="status" className="dp-success">{notice}<button onClick={clear}>知道了</button></div>

  return <div className="dp">
    <header className="dp-heading">
      <div><h1>品检派工</h1><small>更新于 {beijingTime(board.now)}</small></div>
      <div className="dp-tools">
        {browse}
        <button onClick={refresh} disabled={busy || !!uncertain || query.isFetching}><ReloadOutlined spin={query.isFetching} />刷新</button>
        <FullScreen />
        {onLogout && <button onClick={() => open({ kind: 'logout' })}><LogoutOutlined />退出</button>}
      </div>
    </header>
    <nav aria-label="品检派工栏目" className="dp-options dp-tabs">
      {(Object.keys(screens) as (keyof typeof screens)[]).filter(k => manager || !['machine', 'report', 'audit'].includes(k)).map(k =>
        <button key={k} aria-pressed={screen === k} onClick={() => { setScreen(k); clear(); setSelected(undefined) }}>
          {screens[k]}
        </button>)}
    </nav>
    {screen !== 'audit' && <div role="group" aria-label="筛选客户" className="dp-options dp-customers">
      {(['AC', 'A', 'C', 'B'] as const).map(key =>
        <button key={key} aria-pressed={customer === key} disabled={busy || !!uncertain}
          onClick={() => { setCustomer(key); setSelected(undefined); clear() }}>
          {key === 'AC' ? '翔邦 + 艾斯霖' : customers[key]}
        </button>)}
    </div>}
    {!panel && <>{refreshError}{feedback}</>}
    <fieldset disabled={busy || !!uncertain || !!query.error || query.isPaused}>
      {(screen === 'manual' || machine) && <>
        {!machine && !readOnly && <section>
          <div className="dp-split">
            <h2><i>1</i> 选人</h2>
            <button className="dp-accent" onClick={() => open({ kind: 'temporary' })}><PlusCircleFilled />
              {customer === 'B' ? ' 华橡无单派工 / 返工' : ' 临时返工/补检'}
            </button>
          </div>
          <People employees={board.employees} active={active} paused={pausedManual} selected={selected ? [selected] : []}
            choose={id => { setLatest([]); clear(); setSelected(id === selected ? undefined : id) }} />
          {!current.length && active.some(log => log.process !== 'MACHINE') && <small>点正在做的人员，可暂停、完工或撤回。</small>}
        </section>}
        {!!current.length && <section>
          {machine && <h2>正在机检</h2>}
          <Records logs={current} {...shared} />
        </section>}
        {machine && !!current.length && <p className="dp-callout">换规格 · 点下面的产品开始，自动结束上一项机检。</p>}
        {!!paused.length && <section className="dp-paused">
          <h2>{machine ? '已暂停的机检任务' : '已暂停待续接'}</h2>
          <Records logs={paused} {...shared} />
        </section>}
        {!machine && !readOnly && <div className="dp-split dp-hint">
          <h2><i>2</i> {chosen ? '给' + chosen.name + '选产品' : '点产品，选工序'}</h2>
          {chosen && <button onClick={() => setSelected(undefined)}>取消选人</button>}
        </div>}
        <Queue key={screen + customer} sources={waiting} active={active} machine={machine} {...shared} />
      </>}
      {screen === 'records' && <Records key={customer} logs={logs} history {...shared} />}
      {screen === 'recovery' && <Queue key={customer} sources={sources} active={active} recovery {...shared} />}
      {manager && screen === 'report' && <DispatchReport customer={customer} />}
      {manager && screen === 'audit' && <DispatchAudit />}
    </fieldset>
    {panel && <Modal open centered width={panel.kind === 'temporary' ? 970 : panel.kind === 'edit' ? 710 :
      panel.kind === 'start' && !panel.machine ? 890 : 590} footer={null} closable={false}
      styles={{ container: { background: '#ffffff' }, mask: { background: 'rgba(15,33,29,0.55)' } }}
      mask={{ closable: false }} keyboard={!busy && !uncertain} onCancel={() => open()}
      title={<div className="dp dp-split">
        <button disabled={busy || !!uncertain} onClick={() => open(panel.kind === 'start' && panel.temporary ? { kind: 'temporary' } : undefined)}>返回</button>
        <h2>{panel.kind === 'temporary' && customer === 'B' ? '选华橡产品' : titles[panel.kind]}</h2>
      </div>}>
      <div className="dp dp-modal">
        {refreshError}
        {feedback}
        <fieldset disabled={busy || !!uncertain || !!query.error || query.isPaused}>
          {panel.kind === 'temporary' && <ProductList sources={sources} open={open} />}
          {panel.kind === 'start' && <Start panel={panel} board={board} active={working} paused={pausedManual} selected={chosen?.id} send={send} />}
          {panel.kind === 'resume' && <Resume log={panel.log} board={board} send={send} />}
          {panel.kind === 'route' && <ChooseRoute source={panel.source} send={send} />}
          {panel.kind === 'edit' && <RecordEditor log={panel.log} board={board} manager={manager} send={send} />}
          {(panel.kind === 'void' || panel.kind === 'restore') && <div className="dp-stack">
            <ProductCard source={panel.log.source} badge={false} />
            <h3>{panel.log.employee_name} · {steps[panel.log.process]} · {beijingTime(panel.log.started_at)}</h3>
            <p>{panel.kind === 'void' ? '撤回后不计工时，负责人可恢复。订单、出货和库存都不变。' : '恢复后重新计入工时。'}</p>
            <button className={panel.kind === 'void' ? 'dp-remove' : 'dp-primary'} onClick={() => send({
              action: panel.kind === 'void' ? 'void' : 'restore', log_id: panel.log.id, version: panel.log.version,
            }, panel.kind === 'void' ? '已撤回' : '已恢复')}>
              {panel.kind === 'void' ? '确认撤回' : '确认恢复'}
            </button>
          </div>}
          {panel.kind === 'logout' && onLogout && <div className="dp-stack">
            <p>下次使用需要重新登录。正在做的工作会继续计时。</p>
            {logoutError && <p role="alert">退出失败，请检查网络后重试。</p>}
            <button className="dp-danger" onClick={() => void onLogout().catch(() => setLogoutError(true))}>确认退出登录</button>
          </div>}
        </fieldset>
      </div>
    </Modal>}
  </div>
}
