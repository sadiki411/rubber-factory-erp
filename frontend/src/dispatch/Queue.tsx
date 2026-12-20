import { ArrowRightOutlined, CheckOutlined, RollbackOutlined, SwapOutlined } from '@ant-design/icons'
import { useState } from 'react'
import type { Panel } from './Actions'
import { ProductCard } from './ProductCard'
import { SearchBar } from './SearchBar'
import { searchSources, type Search } from './search'
import { steps } from './format'
import type { Send, Source, WorkLog } from './types'

interface Props {
  sources: Source[]
  active: WorkLog[]
  readOnly: boolean
  open: (panel: Panel) => void
  send: Send
  machine?: boolean
  recovery?: boolean
}
const groups = [
  ['DONE', '已下机待安排'],
  ['LIVE', '生产中可提前领检'],
  ['RETURN', '退货返工待安排'],
] as const

function canChangeDirection(item: Source) {
  return item.stage !== 'CHOOSE' && (item.stage !== 'WHOLE' || item.whole_mold !== 'REQUIRED')
}

function Product({ item, open, send, machine, readOnly, recovery, active }: Omit<Props, 'sources'> & { item: Source }) {
  const route = () => open({ kind: 'route', source: item })
  const start = () => open({ kind: 'start', source: item, machine })
  const choose = item.stage === 'CHOOSE'
  const whole = item.stage === 'WHOLE'
  const returned = item.group === 'RETURN'
  const crew = active.filter(log => log.source.key === item.key && log.employee_id != null)
  const action = machine ? '安排机检' : choose ? '选择去向' : whole ? '安排看整模' : returned ? '安排返工' : '安排人工检'
  const ref = { action: 'route', source_key: item.key, version: item.version } as const
  return <article className="dp-box dp-item">
    {!!crew.length && <span className="dp-crew">{crew.length} 人在做 · {crew.map(log =>
      log.employee_name + '（' + steps[log.process] + '）').join('、')}</span>}
    {recovery || readOnly ? <ProductCard source={item} /> :
      <button className="dp-cover" onClick={choose ? route : start}>
        <ProductCard source={item} />
        <span>{action} <ArrowRightOutlined /></span>
      </button>}
    {!readOnly && <div className={returned && item.customer === 'A' && !recovery && !machine ? 'dp-options dp-return' : 'dp-options'}>
      {recovery
        ? item.stage === 'MACHINE'
          ? <button onClick={() => send({ ...ref, stage: 'MANUAL' }, '已改回人工检')}><SwapOutlined /> 改回人工检</button>
          : <button onClick={() => send({ ...ref, stage: 'RESET' }, '已恢复待安排')}><RollbackOutlined /> 恢复待安排</button>
        : machine
          ? <button onClick={() => send({ ...ref, stage: 'MANUAL' }, '已改回人工检')}><SwapOutlined /> 改回人工检</button>
          : choose ? <button onClick={start}>直接选工序</button>
          : canChangeDirection(item) && <>
              {!whole && !returned && <button onClick={() => send({ ...ref, stage: 'MACHINE' }, '已转给负责人机检')}>转品检机</button>}
              <button onClick={route}><SwapOutlined /> {whole ? '不用看整模' : '改去向'}</button>
            </>}
      {returned && item.customer === 'A' && !recovery && !machine &&
        <button onClick={() => send({ ...ref, stage: 'SKIP' }, '已收起，原退货单不变。可在「去向与恢复」找回')}>
          <CheckOutlined /> 免返工跳过
        </button>}
    </div>}
  </article>
}

export function Queue(props: Props) {
  const { sources, machine, recovery } = props
  const [query, setQuery] = useState<Search>({})
  const all = sources.filter(s => {
    if (!s.queue || s.archived || s.group === 'PRODUCT') return false
    if (recovery) return s.stage === 'MACHINE' || (s.version > 0 && ['SKIP', 'DONE'].includes(s.stage))
    return machine ? s.stage === 'MACHINE' : ['WHOLE', 'MANUAL', 'CHOOSE'].includes(s.stage)
  })
  const rows = searchSources(all, query)
  const filter = <SearchBar sources={all} query={query} change={setQuery} />
  const grid = (items: Source[]) => <div className={items.some(canChangeDirection) ? 'dp-grid dp-paired' : 'dp-grid'}>
    {items.map(item => <Product key={item.key} item={item} {...props} />)}
  </div>
  if (machine || recovery) return <section>
    <h2>{machine ? '品检机待检队列' : '已转机检、已收起和已完工'}</h2>
    {filter}
    {recovery && <p>原单已结的工作，可从「最近记录」重新打开。</p>}
    {rows.length ? grid(rows) : <p>暂无{machine ? '待机检的产品' : '可恢复的安排'}</p>}
  </section>
  const searching = query.specification?.text.trim() || query.material?.text.trim()
  return <div className="dp-stack">
    {filter}
    {searching ? (rows.length ? grid(rows) : <p>没有符合条件的产品，请清空后重选。</p>) : groups.map(([key, title]) => {
      const group = rows.filter(s => s.group === key)
      const whole = group.filter(s => s.stage === 'WHOLE')
      const other = group.filter(s => s.stage !== 'WHOLE')
      return <section key={key}>
        <h2>{title} <span>{group.length}</span></h2>
        {!group.length && <div className="dp-empty">暂无待安排的{key === 'RETURN' ? '退货' : '产品'}</div>}
        {!!group.length && grid([...whole, ...other])}
      </section>
    })}
  </div>
}

export function ProductList({ sources, open }: Pick<Props, 'sources' | 'open'>) {
  const [query, setQuery] = useState<Search>({})
  const available = sources.filter(s => s.group === 'PRODUCT' && !s.archived)
  const products = searchSources(available, query)
  return <>
    <SearchBar sources={available} query={query} change={setQuery} />
    <div className="dp-grid">
      {!products.length && <p>暂无符合条件的产品，请核对客户和产品档案。</p>}
      {products.map(source => <button className="dp-box dp-select-product" key={source.key} onClick={() => open({ kind: 'start', source, temporary: true })}>
        <ProductCard source={source} badge={false} />
      </button>)}
    </div>
  </>
}
