import { useState } from 'react'
import { PictureOutlined } from '@ant-design/icons'
import { beijingTime, quantity, sourceParts, stages } from './format'
import type { Source } from './types'

function Photo({ src, name }: { src: string; name: string }) {
  const [failed, setFailed] = useState(false)
  if (!src || failed) return <span className="dp-no-photo"><PictureOutlined />暂无照片</span>
  return <img loading="lazy" alt={name + ' 产品照片'} src={src} onError={() => setFailed(true)} />
}

export function ProductCard({ source: s, badge = true }: { source: Source; badge?: boolean }) {
  return <span className="dp-product">
    <Photo src={s.photo} key={s.photo} name={s.specification} />
    <span className="dp-product-name">
      {badge && <span className={'dp-badge dp-' + s.stage}>{stages[s.stage]}</span>}
      <strong>{s.specification}</strong>
      <b>{s.material}</b>
    </span>
    <span className="dp-order">{sourceParts(s).map((part, i) =>
      <span key={i}>{i > 0 && ' · '}{part}</span>)}</span>
    {s.group === 'DONE' && <b className="dp-time">下机 {beijingTime(s.completed_at)}</b>}
    {s.group === 'LIVE' && <b className="dp-time">{s.run_id ? '生产中可提前领检' : '开放订单'}</b>}
    {s.group === 'RETURN' && <span className="dp-qty">{s.combined ? '本项次退回' : '退回'} {quantity(s.pieces)} 件</span>}
    {s.run_id != null && <span className="dp-qty">
      {s.combined && '多单共用 · 任务合计 '}{quantity(s.molds)} 模 · 折算 {quantity(s.pieces)} 件
    </span>}
  </span>
}
