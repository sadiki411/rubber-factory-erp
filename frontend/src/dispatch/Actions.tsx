import { useState } from 'react'
import { ArrowRightOutlined, CheckCircleFilled, PlayCircleFilled, ToolOutlined, UserOutlined } from '@ant-design/icons'
import type { Board, Employee, Send, Source, Stage, Step, WorkLog } from './types'
import { customers, steps } from './format'
import { ProductCard } from './ProductCard'
import { overtimeShift } from './shift'

export type Panel =
  | { kind: 'temporary' }
  | { kind: 'start'; source: Source; temporary?: boolean; machine?: boolean }
  | { kind: 'route'; source: Source }
  | { kind: 'resume'; log: WorkLog }
  | { kind: 'edit' | 'void' | 'restore'; log: WorkLog }
  | { kind: 'logout' }

export function People({ employees, active, paused = [], selected, choose }: {
  employees: Employee[]
  active: WorkLog[]
  paused?: WorkLog[]
  selected: number[]
  choose: (id: number) => void
}) {
  return <div className="dp-workers">
    {!employees.length && <p>没有可选人员，请负责人检查员工档案</p>}
    {employees.map(e => {
      const work = active.find(a => a.employee_id === e.id && a.process !== 'MACHINE')
      const pending = paused.filter(log => log.employee_id === e.id).length
      const chosen = selected.includes(e.id)
      return <button key={e.id} className={work ? 'dp-working' : undefined} aria-pressed={chosen} onClick={() => choose(e.id)}>
        <b>{chosen ? <CheckCircleFilled /> : <UserOutlined />} {e.name}</b>
        {work && <small><PlayCircleFilled />{steps[work.process]} · {work.source.specification}</small>}
        {pending > 0 && <small>暂停 {pending} 项</small>}
      </button>
    })}
  </div>
}

function ClockButton({ shifts, disabled, title, onStart }: {
  shifts: NonNullable<ReturnType<typeof overtimeShift>>[]
  disabled?: boolean
  title: string
  onStart: (overtime: boolean) => void
}) {
  const [confirmed, setConfirmed] = useState(false)
  return <>
    {!!shifts.length && <div className="dp-callout">
      <p role="alert"><strong>{shifts.map(s => '已过' + s.name + '下班时间（' + s.end + '）').join('、')}</strong>。如需加班，请勾选后再开始。</p>
      <label className="dp-check">
        <input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />
        本次按加班计时
      </label>
    </div>}
    <button className="dp-primary dp-large" disabled={disabled || (!!shifts.length && !confirmed)}
      onClick={() => onStart(!!shifts.length && confirmed)}>
      <PlayCircleFilled /> {title}
    </button>
  </>
}

export function Resume({ log, board, send }: { log: WorkLog; board: Board; send: Send }) {
  const employee = board.employees.find(e => e.id === log.employee_id)
  const shift = overtimeShift(board.now, employee)
  const done = log.status === 'DONE'
  return <div className="dp-stack">
    <ProductCard source={log.source} badge={false} />
    <h3>{employee?.name || log.employee_name} · {steps[log.process]}</h3>
    <ClockButton key={shift?.key} shifts={shift ? [shift] : []} title={done ? '重新打开' : '继续'}
      onStart={overtime => send({
        action: done ? 'reopen' : 'resume', log_id: log.id, version: log.version, overtime,
      }, overtime ? '已开始加班计时' : '已从现在开始计时')} />
  </div>
}

export function Start({ panel, selected, board, active, paused, send }: {
  panel: Extract<Panel, { kind: 'start' }>
  selected?: number
  board: Board
  active: WorkLog[]
  paused?: WorkLog[]
  send: Send
}) {
  const { source, machine, temporary } = panel
  const [ids, setIds] = useState<number[]>(!machine && selected ? [selected] : [])
  const employees = board.employees.filter(e => ids.includes(e.id))
  const unordered = temporary && source.customer === 'B'
  const choices: Step[] = machine ? ['MACHINE'] : (temporary && !unordered) || source.group === 'RETURN' ? ['REWORK']
    : source.stage === 'WHOLE' && !unordered ? ['WHOLE', 'CHECK', 'TRIM', 'REWORK'] : ['CHECK', 'TRIM', 'WHOLE', 'REWORK']
  const [process, setProcess] = useState(choices[0])
  const previous = active.filter(log => machine ? log.process === 'MACHINE' : log.employee_id && ids.includes(log.employee_id))
  const same = (log: WorkLog) => log.source.key === source.key && log.process === process && log.temporary === !!temporary
  const shifts = employees.map(e => overtimeShift(board.now, e)).filter(s => s !== undefined)
  const names = employees.map(e => e.name).join('、')
  const multiple = ids.length > 1
  return <div className={machine ? 'dp-stack' : 'dp-stack dp-start'}>
    <ProductCard source={source} badge={!temporary} />
    {!machine && <div>
      <div className="dp-split"><h3>安排给谁？可多选</h3>
        {!!ids.length && <button onClick={() => setIds([])}>清空换人</button>}
      </div>
      <People employees={board.employees} active={active} paused={paused} selected={ids}
        choose={id => setIds(ids.includes(id) ? ids.filter(i => i !== id) : [...ids, id])} />
    </div>}
    {choices.length > 1 && <div className="dp-options dp-steps">{choices.map(step =>
      <button key={step} aria-pressed={step === process} onClick={() => setProcess(step)}>{steps[step]}</button>)}</div>}
    {temporary && <p>{unordered ? '华橡无单派工，只记本次作业，不生成订单。' : '先计返工用时，之后可在记录里关联退货单。'}</p>}
    {previous.map(log => <div className="dp-callout" key={log.id}>
      {log.employee_name} {same(log) ? '这项工作已经开始了，请取消选中' :
        '开始后会自动结束上一项 · ' + customers[log.source.customer] + ' ' + log.source.specification + ' / ' + log.source.material + ' ' + steps[log.process]}
    </div>)}
    {multiple && <strong>{employees.length} 人一起做 · {names}</strong>}
    <ClockButton key={ids.join('/') + shifts.map(s => s.key).join('/')} shifts={shifts}
      disabled={(!machine && (!ids.length || employees.length !== ids.length)) || previous.some(same)}
      title={machine ? '开始机检' : (unordered ? '华橡 · ' : '') + '开始' + steps[process] + (multiple ? '（' + employees.length + '人）' : '')}
      onStart={overtime => send({
        action: 'start', source_key: source.key, version: source.version,
        ...(multiple ? { employee_ids: ids } : { employee_id: machine ? null : ids[0] }),
        process, temporary: !!temporary, overtime,
      }, (multiple ? names + ' ' : '') + '已开始' + steps[process] + (overtime ? '，已确认加班' : ''))} />
  </div>
}

export function ChooseRoute({ source, send }: { source: Source; send: Send }) {
  const whole = source.stage === 'WHOLE'
  const allowChoice = !whole || source.whole_mold !== 'REQUIRED'
  function route(stage: Stage | 'RESET', message: string) {
    send({ action: 'route', source_key: source.key, version: source.version, stage }, message)
  }
  return <div className="dp-stack">
    <ProductCard source={source} />
    {whole && <p>{allowChoice ? '确认这批不用看整模，可直接选去向。' : '这批需要先看整模，完工后再选去向。'}</p>}
    {allowChoice && <p>转入或转出机检会暂停原方向的作业。看整模、初检、修边可以同时安排。</p>}
    {allowChoice && <div className="dp-options">
      {source.stage !== 'MANUAL' && <button className={source.mode === 'MANUAL' ? 'dp-primary' : ''}
        onClick={() => route('MANUAL', '已转人工品检')}><UserOutlined /> 转人工品检{source.mode === 'MANUAL' && <small>默认</small>}</button>}
      {source.stage !== 'MACHINE' && <button className={source.mode === 'MACHINE' ? 'dp-primary' : ''}
        onClick={() => route('MACHINE', '已转给负责人机检')}><ToolOutlined /> 转品检机{source.mode === 'MACHINE' && <small>默认</small>}</button>}
    </div>}
    {!whole && source.group !== 'RETURN' &&
      <button onClick={() => route('WHOLE', '已回到待看整模')}>回到待看整模</button>}
    {source.group !== 'RETURN' && (source.stage === 'MANUAL' || source.stage === 'MACHINE') &&
      <button onClick={() => route('CHOOSE', '已恢复选择去向')}>返回上一步 · 重选去向</button>}
    {source.stage !== 'SKIP' && source.stage !== 'DONE' &&
      <button onClick={() => route('DONE', '已收起，可在「去向与恢复」找回')}>已安排完 · 收起 <ArrowRightOutlined /></button>}
  </div>
}
