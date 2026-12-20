import { Button, Tag } from 'antd'
import { useNavigate } from 'react-router-dom'
import type { MoldAsset } from '../types'
import './cavities.css'

export function CavityStatus({ mold, detail }: { mold: MoldAsset; detail?: boolean }) {
  const navigate = useNavigate()
  const status = mold.cavity_summary
  if (!status) return null
  return <div className="cad-status">
    <Tag color={status.open ? 'red' : 'default'}>待修 {status.open} 孔</Tag>
    <Tag color="#556271">死穴 {status.dead}</Tag>
    <Button type="link" onClick={e => { e.stopPropagation(); navigate(`/molds/${mold.id}/cavities`) }}>
      {status.mapped ? '已建穴位图' : '未建图'} ›
    </Button>
    {detail && <span>总孔 {status.total ?? '—'} · 参考有效孔数 {status.effective ?? '—'} · 台账默认 {mold.default_cavities ?? '未填'}</span>}
  </div>
}
