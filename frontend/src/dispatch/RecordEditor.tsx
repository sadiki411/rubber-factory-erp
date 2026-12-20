import { useState } from 'react'
import { beijingInput, customers, sourceLabel, steps } from './format'
import { SearchBar } from './SearchBar'
import { searchSources, type Search } from './search'
import { OutputField } from './OutputField'
import { enteredOutput } from './output'
import type { Board, Send, Source, Step, WorkLog } from './types'

const groups = { RETURN: '关联退货单', DONE: '已下机', LIVE: '生产任务与订单', PRODUCT: '按产品归集' }
const format = (s: Source) => s.specification + ' / ' + s.material + ' · ' + sourceLabel(s)
function actualTime(input: string, original: string | null) {
  if (original && input === beijingInput(original)) return original
  return input + (input.length === 16 ? ':00' : '') + '+08:00'
}

export function RecordEditor({ log, board, manager, send }: { log: WorkLog; board: Board; manager: boolean; send: Send }) {
  const [step, setStep] = useState(log.process)
  const [employee, setEmployee] = useState(log.employee_id)
  const [sourceKey, setSourceKey] = useState(log.source.archived ? '' : log.source.key)
  const [customer, setCustomer] = useState(log.source.customer)
  const [query, setQuery] = useState<Search>({})
  const [start, setStart] = useState(beijingInput(log.started_at))
  const [end, setEnd] = useState(beijingInput(log.ended_at))
  const [overtime, setOvertime] = useState(log.overtime)
  const [notes, setNotes] = useState(log.notes)
  const all = board.sources.filter(s => !s.archived && s.customer === customer)
  const sources = searchSources(all, query)
  const selected = sources.find(s => s.key === sourceKey)
  return <form className="dp-edit" onSubmit={event => {
    event.preventDefault()
    if (!selected) return
    send({
      action: 'edit', log_id: log.id, version: log.version, source_key: selected.key, process: step,
      employee_id: employee, started_at: actualTime(start, log.started_at),
      ended_at: end ? actualTime(end, log.ended_at) : null, overtime, notes,
      ...enteredOutput(event.currentTarget, log),
    }, '已更正，工时已重新计算')
  }}>
    <details>
      <summary>查找产品 · {customers[customer]}</summary>
      <div className="dp-options">
        {(['A', 'C', 'B'] as const).map(key =>
          <button type="button" key={key} aria-pressed={customer === key}
            onClick={() => { setCustomer(key); setQuery({}); setSourceKey('') }}>{customers[key]}</button>)}
      </div>
      <SearchBar sources={all} query={query} change={value => { setQuery(value); setSourceKey('') }} />
    </details>
    <label>产品、订单或退货单
      <select value={sourceKey} onChange={event => setSourceKey(event.target.value)} required>
        {!selected && <option value="">{sources.length ? '请重选来源' : '没有符合条件的来源'}</option>}
        {query.specification?.text || query.material?.text
          ? sources.map(s => <option key={s.key} value={s.key}>{groups[s.group]} · {format(s)}</option>)
          : (Object.keys(groups) as Source['group'][]).map(group => <optgroup key={group} label={groups[group]}>
          {sources.filter(s => s.group === group).map(s => <option key={s.key} value={s.key}>{format(s)}</option>)}
        </optgroup>)}
      </select>
    </label>
    {selected && <p className="dp-callout">本次归到 {format(selected)}</p>}
    <div className="dp-pair">
      <label>工序
        <select value={step} onChange={event => setStep(event.target.value as Step)}>
          {(Object.keys(steps) as Step[]).filter(k => manager || k !== 'MACHINE').map(k =>
            <option key={k} value={k}>{steps[k]}</option>)}
        </select>
      </label>
      <label>作业人
        <select value={employee ?? ''} required={step !== 'MACHINE'} onChange={event => setEmployee(Number(event.target.value) || null)}>
          <option value="">{step === 'MACHINE' ? '不指定' : '请选择'}</option>
          {log.employee_id && !board.employees.some(e => e.id === log.employee_id) && <option value={log.employee_id}>{log.employee_name}</option>}
          {board.employees.map(e => <option value={e.id} key={e.id}>{e.name}</option>)}
        </select>
      </label>
    </div>
    <div className="dp-pair dp-dates">
      <label>开始时间（北京）
        <input type="datetime-local" step="1" value={start} required onChange={event => setStart(event.target.value)} />
      </label>
      <label>实际结束时间（北京）{log.status === 'ACTIVE' && ' · 留空继续计时'}
        <input type="datetime-local" step="1" value={end} required={log.status !== 'ACTIVE'} onChange={event => setEnd(event.target.value)} />
      </label>
    </div>
    <label className="dp-check">
      <input type="checkbox" checked={overtime} onChange={event => setOvertime(event.target.checked)} />
      确认加班延长，按实际结束时间算
    </label>
    {selected && !!end && <OutputField log={log} source={selected} step={step} />}
    <label>备注
      <textarea value={notes} maxLength={500} onChange={event => setNotes(event.target.value)} rows={2} />
    </label>
    <div className="dp-save">
      <button type="submit" className="dp-primary" disabled={!selected}>保存更正</button>
    </div>
  </form>
}
