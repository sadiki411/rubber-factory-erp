import { ExportOutlined, HomeOutlined, SwapOutlined, ToolOutlined } from '@ant-design/icons'
import { App, Button, Drawer, Form, Input, Modal, Select, Space, Typography } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import type { ReactNode } from 'react'
import { ApiError, moldApi, productionApi, slotApi, toList } from '../api/client'
import type { MoldAsset } from '../types'
import { moldCode } from '../types'
import { WriteAccess } from './WriteAccess'
import { useMountCheck } from '../cavities/useMountCheck'

export type MoldAction = 'putaway' | 'move' | 'load-machine' | 'send-out'

const actionMeta: Record<MoldAction, { title: string; submit: string; icon: ReactNode }> = {
  putaway: { title: '模具归位', submit: '确认归位', icon: <HomeOutlined /> },
  move: { title: '库内移位', submit: '确认移位', icon: <SwapOutlined /> },
  'load-machine': { title: '安排上机', submit: '确认上机', icon: <ToolOutlined /> },
  'send-out': { title: '客户收回', submit: '确认客户收回', icon: <ExportOutlined /> },
}

interface Props {
  mold?: MoldAsset
  action?: MoldAction
  initialSlotId?: number
  open: boolean
  onClose: () => void
  onSuccess?: (mold: MoldAsset) => void
}

export function OperationDrawer(props: Props) {
  return <WriteAccess open={props.open} onClose={props.onClose}><OperationDrawerForm {...props} /></WriteAccess>
}

function OperationDrawerForm({ mold, action = 'putaway', initialSlotId, open, onClose, onSuccess }: Props) {
  const [form] = Form.useForm()
  const mount = useMountCheck(open && action === 'load-machine' ? mold?.id : undefined)
  const queryClient = useQueryClient()
  const { message } = App.useApp()
  const meta = action === 'load-machine' && mold?.status === 'ON_MACHINE'
    ? { title: '更换机台', submit: '确认更换机台', icon: <ToolOutlined /> }
    : action === 'putaway' && mold?.status === 'ON_MACHINE'
      ? { title: '模具下机并归位', submit: '确认下机并归位', icon: <HomeOutlined /> }
    : actionMeta[action]

  useEffect(() => {
    if (!open) return
    form.resetFields()
    if (initialSlotId && (action === 'putaway' || action === 'move')) form.setFieldValue('slot_id', initialSlotId)
  }, [form, open, action, mold?.id, initialSlotId])

  const slotsQuery = useQuery({
    queryKey: ['slots', 'available'],
    queryFn: async () => toList(await slotApi.list(true)),
    enabled: open && (action === 'putaway' || action === 'move'),
  })
  const stationsQuery = useQuery({
    queryKey: ['production', 'stations'],
    queryFn: async () => toList(await productionApi.stations()),
    enabled: open && action === 'load-machine',
  })
  const mutation = useMutation({
    mutationFn: (payload: Record<string, unknown>) => moldApi.action(mold!.id, action, { ...payload, ...mount.confirmation }),
    onError: mount.retry,
    onSuccess: async (result) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['molds'] }),
        queryClient.invalidateQueries({ queryKey: ['mold'] }),
        queryClient.invalidateQueries({ queryKey: ['racks'] }),
        queryClient.invalidateQueries({ queryKey: ['slots'] }),
        queryClient.invalidateQueries({ queryKey: ['machines'] }),
        queryClient.invalidateQueries({ queryKey: ['production'] }),
        queryClient.invalidateQueries({ queryKey: ['analytics'] }),
      ])
      message.success(`${meta.title}成功`)
      onSuccess?.(result)
      onClose()
    },
  })

  const submit = async (confirmWarnings = false) => {
    try {
      const values = await form.validateFields()
      await mutation.mutateAsync({ ...values, confirm_warnings: confirmWarnings })
    } catch (error) {
      if (error instanceof ApiError) message.error(error.message)
    }
  }

  const handleSubmit = async () => {
    try {
      const values = await form.validateFields()
      await mutation.mutateAsync({ ...values, confirm_warnings: false })
    } catch (error) {
      if (!(error instanceof ApiError)) return
      const warnings = error.data?.warnings
      if (error.status === 409 && Array.isArray(warnings) && warnings.length) {
        Modal.confirm({
          title: '需要确认叠放风险',
          content: <div>{warnings.map((warning: string) => <p key={warning}>{warning}</p>)}</div>,
          okText: '已检查，继续',
          cancelText: '返回检查',
          onOk: () => submit(true),
        })
      } else {
        message.error(error.message)
      }
    }
  }

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={<Space>{meta.icon}<span>{meta.title}</span></Space>}
      size={480}
      className="operation-drawer"
      footer={
        <Space className="drawer-footer-actions">
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" disabled={mount.blocked} loading={mutation.isPending} onClick={handleSubmit}>{meta.submit}</Button>
        </Space>
      }
    >
      <div className="operation-subject">
        <Typography.Text type="secondary">当前操作模具</Typography.Text>
        <Typography.Title level={4}>{mold ? moldCode(mold) : '-'}</Typography.Title>
        <Typography.Text>{mold?.mold_model?.code || mold?.model?.code} · {mold?.mold_model?.product_name || mold?.model?.product_name}</Typography.Text>
      </div>
      {mount.notice}
      <Form form={form} layout="vertical" requiredMark="optional">
        {(action === 'putaway' || action === 'move') && (
          <Form.Item name="slot_id" label="目标库位" rules={[{ required: true, message: '请选择目标库位' }]}>
            <Select
              showSearch
              optionFilterProp="label"
              loading={slotsQuery.isLoading}
              placeholder="搜索库位编码"
              options={(slotsQuery.data || []).map((slot) => ({ value: slot.id, label: slot.display_code }))}
            />
          </Form.Item>
        )}
        {action === 'load-machine' && (
          <Form.Item name="machine_id" label="机台" rules={[{ required: true, message: '请选择机台' }]}>
            <Select
              showSearch
              optionFilterProp="label"
              loading={stationsQuery.isLoading}
              placeholder={mold?.status === 'ON_MACHINE' ? '选择新的机台' : '选择机台'}
              options={(stationsQuery.data || []).filter((item) => item.is_active && item.machine && item.machine.is_active !== false && item.machine.id !== mold?.machine?.id).map((item) => ({ value: item.machine!.id, label: `${item.code}号机台 · ${item.machine!.name}` }))}
            />
          </Form.Item>
        )}
        {action === 'send-out' && <Typography.Text type="secondary">该操作表示模具由客户收回，无需选择去向。</Typography.Text>}
        <Form.Item name="note" label="操作备注">
          <Input.TextArea rows={4} maxLength={300} showCount placeholder="可填写操作原因或补充说明" />
        </Form.Item>
      </Form>
    </Drawer>
  )
}
