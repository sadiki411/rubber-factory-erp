import { CheckCircleFilled, PauseCircleFilled, PlayCircleFilled, UndoOutlined } from '@ant-design/icons'
import { useState } from 'react'
import { beijingTime, duration, sourceLabel, statusNames, steps } from './format'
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
  return <div className={history ? 'dp-records' : 'dp-records dp-current'}>
    {logs.slice(0, history ? count : logs.length).map(log => {
      const active = log.status === 'ACTIVE'
      const machine = log.process === 'MACHINE'
      const done = log.status === 'DONE'
      const removed = log.status === 'VOID'
      const ref = { log_id: log.id, version: log.version }
      const resume = () => {
        if (!machine && overtimeShift(board.now, board.employees.find(e => e.id === log.employee_id))) {
          open({ kind: 'resume', log })
          return
        }
        send({ action: done ? 'reopen' : 'resume', ...ref }, '已从现在开始计时')
      }
      const pausedMessage = machine ? '已暂停，可在品检机页继续' : '已暂停，可到最近记录继续'
      return <article className={'dp-box dp-record' + (removed ? ' dp-void' : '')} key={log.id}>
        <div>
          <h3>{log.employee_name || (machine ? '品检机' : '未指定')} · {log.source.specification} / {log.source.material}</h3>
          <p><b>{log.temporary ? '临时返工' : steps[log.process]}</b> · {log.auto_paused && log.status === 'PAUSED' ? '下班已暂停' : statusNames[log.status]}</p>
          <small>{sourceLabel(log.source)}</small>
          {log.source.archived && <p className="dp-callout">原来源已停用，请更正关联</p>}
          <p>{beijingTime(log.started_at)} {log.ended_at && '至 ' + beijingTime(log.ended_at)}
            {' · '}{duration(log.effective_seconds)}{log.overtime && ' · 加班'}</p>
          {history && <small>记录 #{log.id} {log.notes}</small>}
        </div>
        {!readOnly && <div className="dp-stack">
          {removed ? manager && <button onClick={() => open({ kind: 'restore', log })}>恢复记录</button> : <>
            <div className="dp-options">
              {active
                ? <button onClick={() => send({ action: 'pause', ...ref }, log.source.archived ? '已暂停，请更正关联' : pausedMessage)}><PauseCircleFilled /> 暂停</button>
                : !log.source.archived && <button onClick={resume}><PlayCircleFilled /> {done ? '重新打开' : '继续'}</button>}
              {!done && <button className="dp-primary" onClick={() => send({ action: 'finish', ...ref }, '已完工')}><CheckCircleFilled /> 完工</button>}
            </div>
            {!history && machine && !log.source.archived && log.source.stage === 'MACHINE' &&
              <button onClick={() => send({
                action: 'route', source_key: log.source.key, version: log.source.version, stage: 'MANUAL',
              }, '已改回人工检')}>改回人工检</button>}
            {(history || log.source.archived) && <button onClick={() => open({ kind: 'edit', log })}>
              {log.source.archived ? '更正关联' : log.temporary ? '更正 / 关联退货单' : '更正 / 加班'}
            </button>}
            <button className="dp-danger" onClick={() => open({ kind: 'void', log })}><UndoOutlined /> 点错了·撤回/删除</button>
          </>}
        </div>}
      </article>
    })}
    {history && !logs.length && <p>暂无作业记录</p>}
    {history && logs.length > count && <button onClick={() => setCount(count + 30)}>看更早的记录</button>}
  </div>
}
