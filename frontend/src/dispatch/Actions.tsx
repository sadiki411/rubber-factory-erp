import { useState } from 'react'
import { ArrowRightOutlined, CheckCircleFilled, PlayCircleFilled, ToolOutlined, UserOutlined } from '@ant-design/icons'
import type { Board, Employee, Send, Source, Stage, Step, WorkLog } from './types'
import { steps } from './format'
import { ProductCard } from './ProductCard'
import { overtimeShift } from './shift'

export type Panel =
  | { kind: 'temporary' }
  | { kind: 'start'; source: Source; temporary?: boolean; machine?: boolean }
  | { kind: 'route'; source: Source }
  | { kind: 'resume'; log: WorkLog }
  | { kind: 'edit' | 'void' | 'restore'; log: WorkLog }
  | { kind: 'logout' }

export function People({ employees, active, selected, choose }: {
  employees: Employee[]
  active: WorkLog[]
  selected?: number
  choose: (id: number) => void
}) {
  return <div className="dp-workers">
    {!employees.length && <p>没有可选人员，请负责人检查员工档案</p>}
    {employees.map(e => {
      const work = active.find(a => a.employee_id === e.id && a.process !== 'MACHINE')
      return <button key={e.id} className={work ? 'dp-working' : undefined} aria-pressed={e.id === selected} onClick={() => choose(e.id)}>
        <b>{e.id === selected ? <CheckCircleFilled /> : <UserOutlined />} {e.name}</b>
        {work && <small><PlayCircleFilled />{steps[work.process]} · {work.source.specification}</small>}
      </button>
    })}
  </div>
}

function ClockButton({ shift, disabled, title, onStart }: {
  shift: ReturnType<typeof overtimeShift>
  disabled?: boolean
  title: string
  onStart: (overtime: boolean) => void
}) {
  const [confirmed, setConfirmed] = useState(false)
  return <>
    {shift && <div className="dp-callout">
      <p role="alert"><strong>已过{shift.name}下班时间（{shift.end}）</strong>。如需加班，请勾选后再开始。</p>
      <label className="dp-check">
        <input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />
        本次按加班计时
      </label>
    </div>}
    <button className="dp-primary dp-large" disabled={disabled || (!!shift && !confirmed)}
      onClick={() => onStart(!!shift && confirmed)}>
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
    <ClockButton key={shift?.key} shift={shift} title={done ? '重新打开' : '继续'}
      onStart={overtime => send({
        action: done ? 'reopen' : 'resume', log_id: log.id, version: log.version, overtime,
      }, overtime ? '已开始加班计时' : '已从现在开始计时')} />
  </div>
}

export function Start({ panel, selected, board, active, send }: {
  panel: Extract<Panel, { kind: 'start' }>
  selected?: number
  board: Board
  active: WorkLog[]
  send: Send
}) {
  const { source, machine, temporary } = panel
  const [person, setPerson] = useState(selected)
  const [choose, setChoose] = useState(!selected)
  const employee = board.employees.find(e => e.id === person)
  const choices: Step[] = machine ? ['MACHINE'] : temporary || source.group === 'RETURN' ? ['REWORK']
    : source.stage === 'WHOLE' ? ['WHOLE'] : ['CHECK', 'TRIM', 'REWORK']
  const [process, setProcess] = useState(choices[0])
  const previous = active.find(log => machine ? log.process === 'MACHINE' : log.process !== 'MACHINE' && log.employee_id === person)
  const sameWork = previous && previous.source.key === source.key && previous.process === process
  const shift = overtimeShift(board.now, machine || choose || sameWork ? undefined : employee)
  return <div className="dp-stack">
    <ProductCard source={source} badge={!temporary} />
    {!machine && (!employee || choose
      ? <><h3>安排给谁？</h3><People employees={board.employees} active={active} selected={person}
        choose={id => { setPerson(id); setChoose(false) }} /></>
      : <button onClick={() => setChoose(true)}><UserOutlined /> {employee.name} · 换人</button>)}
    {choices.length > 1 && <div className="dp-options">{choices.map(step =>
      <button key={step} aria-pressed={step === process} onClick={() => setProcess(step)}>{steps[step]}</button>)}</div>}
    {temporary && <p>先计返工用时，之后可在记录里关联退货单。</p>}
    {previous && <div className="dp-callout">{sameWork ? '这项工作已经开始了' :
      '开始后会自动结束上一项 · ' + previous.source.specification + ' / ' + previous.source.material + ' ' + steps[previous.process]}</div>}
    <ClockButton key={shift?.key} shift={shift} disabled={(!machine && (!employee || choose)) || !!sameWork}
      title={machine ? '开始机检' : '开始' + steps[process]}
      onStart={overtime => send({
        action: 'start', source_key: source.key, version: source.version, employee_id: machine ? null : employee!.id,
        process, temporary: !!temporary, overtime,
      }, overtime ? '已开始加班计时' : '已开始' + steps[process])} />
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
    {(source.stage === 'MANUAL' || source.stage === 'MACHINE') && <p>改去向会暂停原来方向的作业。</p>}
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
