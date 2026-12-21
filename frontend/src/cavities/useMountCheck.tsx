import { useState } from 'react'
import { Alert, Button, Modal } from 'antd'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CavityDrawing } from './CavityDrawing'
import { activePoints, cavityApi, spotSummary, viewTransform, type Diagram, type Perspective } from './layout'

export function useMountCheck(id?: number | null) {
  const client = useQueryClient()
  const key = ['mount-check', id]
  const query = useQuery({
    queryKey: key, queryFn: () => cavityApi.read(id!, true), enabled: !!id,
    retry: false, gcTime: 0, staleTime: 0, refetchOnWindowFocus: false,
  })
  const [previousId, setPreviousId] = useState(id)
  const [approved, setApproved] = useState('')
  const [dismissed, setDismissed] = useState('')
  const [second, setSecond] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [perspective, setPerspective] = useState<Perspective>('lower')
  if (previousId !== id) {
    setPreviousId(id)
    setApproved('')
    setDismissed('')
    setExpanded(false)
    setPerspective('lower')
    setSecond(false)
  }
  const data = query.data
  const { open, dead, effective } = data ? activePoints(data) : { open: [], dead: 0, effective: 0 }
  const token = data?.repair_confirmation
  const accepted = !!token && token === approved
  const warning = !!open.length && !accepted
  const reset = () => { setDismissed(''); setApproved(''); setSecond(false) }
  const retry = (error: unknown) => {
    const latest = (error as { data?: { mount_warning?: Diagram } })?.data?.mount_warning
    if (latest && latest.mold_id === id) {
      client.setQueryData(key, latest)
      reset()
    }
  }
  const gentle = dead ? `该模具含 ${dead} 个死定点（参考有效孔数 ${effective}）` : ''
  const notice = !id ? null : <div className="cad-notice">
    {query.isPending && <span>正在核对模具定点…</span>}
    {query.isError && <Alert type="warning" title="定点读取失败，上机时将再次校验" action={<Button onClick={() => void query.refetch()}>重试</Button>}/>}
    {!!gentle && <Alert type="warning" title={gentle}/>}
    {!!open.length && data && <>
      <Alert type="error" title={`待修 ${open.length} 孔${accepted ? ' · 已确认紧急带病上模' : ' · 请先核对'}`}
        action={<Button onClick={reset}>核对</Button>}/>
      <Modal className="cad-modal" width={650} open={warning && token !== dismissed}
        title={`${data.asset_code} · 尚有 ${open.length} 孔待修`} maskClosable={false} destroyOnHidden
        onCancel={() => { setDismissed(token || ''); setSecond(false) }}
        okText={second ? '确认带病上模并留痕' : '紧急带病上模'} okButtonProps={{ danger: true, disabled: !token }}
        cancelText="返回检查" onOk={() => {
          if (!second) return setSecond(true)
          setApproved(token!)
          setSecond(false)
        }}>
        {second && <Alert showIcon type="error" title="确认带病上模？" description="提交上机后将记录确认人、时间、孔位和缺陷快照，待修事项继续保留。"/>}
        {gentle && <p>{gentle}</p>}
        <div style={{ maxHeight: '26vh', overflowY: 'auto' }}>
          {open.map(p => <p className="cad-red" key={p.code}>{p.number}号 · {p.code} {p.face} · {p.defect} {p.note}
            {data.layout && !!p.spots?.length && <small> · {spotSummary(p.spots, viewTransform(data.layout, perspective))}</small>}</p>)}
        </div>
        <Button block onClick={() => { setExpanded(!expanded); setPerspective('lower') }}>{expanded ? '收起' : '展开'} CAD 穴位图</Button>
        {expanded && data.layout && <CavityDrawing compact asset={data.asset_code} layout={data.layout} points={data.points} perspective={perspective} onPerspective={setPerspective}/>}
      </Modal>
    </>}
  </div>
  return { notice, blocked: !!id && (query.isPending || warning), retry,
    confirmation: accepted ? { repair_confirmation: token } : {} }
}
