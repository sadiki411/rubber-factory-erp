import { ArrowRightOutlined, CheckOutlined, RollbackOutlined, SwapOutlined } from '@ant-design/icons'
import type { Panel } from './Actions'
import { ProductCard } from './ProductCard'
import type { Send, Source } from './types'

interface Props {
  sources: Source[]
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

function Product({ item, open, send, machine, readOnly, recovery }: Omit<Props, 'sources'> & { item: Source }) {
  const route = () => open({ kind: 'route', source: item })
  const start = () => open({ kind: 'start', source: item, machine })
  const choose = item.stage === 'CHOOSE'
  const whole = item.stage === 'WHOLE'
  const returned = item.group === 'RETURN'
  const action = machine ? '安排机检' : choose ? '选择去向' : whole ? '安排看整模' : returned ? '安排返工' : '安排人工检'
  const ref = { action: 'route', source_key: item.key, version: item.version } as const
  return <article className="dp-box dp-item">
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
  const rows = sources.filter(s => {
    if (!s.queue || s.archived || s.group === 'PRODUCT') return false
    if (recovery) return s.stage === 'MACHINE' || (s.version > 0 && ['SKIP', 'DONE'].includes(s.stage))
    return machine ? s.stage === 'MACHINE' : ['WHOLE', 'MANUAL', 'CHOOSE'].includes(s.stage)
  })
  const grid = (items: Source[]) => <div className={items.some(canChangeDirection) ? 'dp-grid dp-paired' : 'dp-grid'}>
    {items.map(item => <Product key={item.key} item={item} {...props} />)}
  </div>
  if (machine || recovery) return <section>
    <h2>{machine ? '品检机待检队列' : '已转机检、已收起和已完工'}</h2>
    {recovery && <p>原单已结的工作，可从「最近记录」重新打开。</p>}
    {rows.length ? grid(rows) : <p>暂无{machine ? '待机检的产品' : '可恢复的安排'}</p>}
  </section>
  return <div className="dp-stack">
    {groups.map(([key, title]) => {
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
