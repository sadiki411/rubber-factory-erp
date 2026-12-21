import { CheckCircleFilled, PauseCircleFilled, PlayCircleFilled, UndoOutlined } from '@ant-design/icons'
import { useState } from 'react'
import { beijingTime, duration, quantity, sourceLabel, statusNames, steps } from './format'
import { enteredOutput } from './output'
import { OutputField } from './OutputField'
import { SearchBar } from './SearchBar'
import { searchSources, type Search } from './search'
import type { Panel } from './Actions'
import { overtimeShift } from './shift'
import type { Board, Send, WorkLog } from './types'

interface Props {
  board: Board
  logs: WorkLog[]
  send: Send
  open: (panel: Panel) => void
  readOnly: boolean
  history?: boolean
  manager: boolean
}

export function Records({ board, logs, send, open, readOnly, history, manager }: Props) {
  const [count, setCount] = useState(30)
  const [query, setQuery] = useState<Search>({})
  const rows = history ? searchSources(logs, query) : logs
  return <div className={history ? 'dp-records' : 'dp-records dp-current'}>
    {history && <SearchBar sources={logs.map(log => log.source)} query={query} change={setQuery} />}
    {rows.slice(0, history ? count : rows.length).map(log => {
      const active = log.status === 'ACTIVE'
      const machine = log.process === 'MACHINE'
      const done = log.status === 'DONE'
      const removed = log.status === 'VOID'
      const superseded = log.status === 'PAUSED' && log.pause_superseded
      const status = superseded ? '暂停段 · 已续接'
        : log.auto_paused && log.status === 'PAUSED' ? '下班已暂停' : statusNames[log.status]
      const temporary = log.temporary && log.source.customer !== 'B'
      const ref = { log_id: log.id, version: log.version }
      const resume = () => {
        if (!machine && overtimeShift(board.now, board.employees.find(e => e.id === log.employee_id))) {
          open({ kind: 'resume', log })
          return
        }
        send({ action: done ? 'reopen' : 'resume', ...ref }, '已从现在开始计时')
      }
      const pausedMessage = machine ? '已暂停，可在品检机页继续'
        : log.temporary ? '已暂停，可到最近记录继续' : '已暂停，可在现场派工页继续'
      return <article className={'dp-box dp-record' + (removed ? ' dp-void' : '')} key={log.id}>
        <div>
          <h3>{log.employee_name || (machine ? '品检机' : '未指定')} · {log.source.specification} / {log.source.material}</h3>
          <p><b>{temporary ? '临时返工' : (log.temporary ? '无单 · ' : '') + steps[log.process]}</b> · {status}</p>
          <small>{sourceLabel(log.source)}</small>
          {log.source.archived && <p className="dp-callout">原来源已停用，请更正关联</p>}
          <p>{beijingTime(log.started_at)} {log.ended_at && '至 ' + beijingTime(log.ended_at)}
            {' · '}{duration(log.effective_seconds)}{log.overtime && ' · 加班'}</p>
          {log.output_pieces != null && <p><b>已登记 {log.pack_count != null && quantity(log.pack_count) + ' 包 · '}{quantity(log.output_pieces)} 件</b></p>}
          {history && log.notes && <small>{log.notes}</small>}
        </div>
        {!readOnly && <div className="dp-stack">
          {removed ? manager && <button onClick={() => open({ kind: 'restore', log })}>恢复记录</button> : <>
            {!superseded && <form key={log.version} className="dp-stack" onSubmit={event => {
              event.preventDefault()
              if (!done) send({ action: 'finish', ...ref, ...enteredOutput(event.currentTarget, log) }, '已完工')
            }}>
              {!done && <OutputField log={log} source={log.source} step={log.process} />}
              <div className="dp-options">
                {active
                  ? <button type="button" onClick={() => send({ action: 'pause', ...ref }, log.source.archived ? '已暂停，请更正关联' : pausedMessage)}><PauseCircleFilled /> 暂停</button>
                  : !log.source.archived && <button type="button" onClick={resume}><PlayCircleFilled /> {done ? '重新打开' : '继续'}</button>}
                {!done && <button type="submit" className="dp-primary"><CheckCircleFilled /> 完工</button>}
              </div>
            </form>}
            {!history && machine && !log.source.archived && log.source.stage === 'MACHINE' &&
              <button onClick={() => send({
                action: 'route', source_key: log.source.key, version: log.source.version, stage: 'MANUAL',
              }, '已改回人工检')}>改回人工检</button>}
            {(history || log.source.archived) && <button onClick={() => open({ kind: 'edit', log })}>
              {superseded ? '更正 / 加班' : log.source.archived ? '更正关联' : temporary ? '更正 / 关联退货单'
                : !active && log.source.customer !== 'A' && !machine && log.process !== 'WHOLE' ? '更正 / 补录产出' : '更正 / 加班'}
            </button>}
            <button className="dp-danger" onClick={() => open({ kind: 'void', log })}><UndoOutlined /> 点错了·撤回/删除</button>
          </>}
        </div>}
      </article>
    })}
    {history && !rows.length && <p>暂无作业记录</p>}
    {history && rows.length > count && <button onClick={() => setCount(count + 30)}>看更早的记录</button>}
  </div>
}
