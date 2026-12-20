import { Alert, App, Button, Col, Drawer, Form, Input, InputNumber, Radio, Row, Select, Space, Switch, Typography, Upload } from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import type { UploadFile } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { masterApi, productSpecificationApi, toList } from '../api/client'
import type { MoldModel, ProductSpecification } from '../types'
import { ProductStandardsPanel } from './ProductStandardsPanel'
import { inspectionModeLabels } from './dispatchDefaults'

interface Props {
  open: boolean
  specification?: ProductSpecification
  onClose: () => void
  materialFirst?: boolean
}

const moldModelApi = masterApi<MoldModel>('mold-models')

export function ProductSpecificationDrawer(props: Props) {
  return <WriteAccess open={props.open} onClose={props.onClose}><ProductSpecificationDrawerForm {...props} /></WriteAccess>
}

function ProductSpecificationDrawerForm({ open, specification, onClose, materialFirst }: Props) {
  const [form] = Form.useForm<Record<string, unknown>>()
  const [files, setFiles] = useState<UploadFile[]>([])
  const queryClient = useQueryClient()
  const { message } = App.useApp()
  const existingImage = specification?.image || null
  const moldModelsQuery = useQuery({
    queryKey: ['mold-models', 'product-specification-options'],
    queryFn: async () => toList(await moldModelApi.list()),
    enabled: open,
  })

  useEffect(() => {
    if (!open) return
    form.resetFields()
    form.setFieldsValue(specification ? {
      ...specification,
      default_inspection_mode: specification.default_inspection_mode ?? 'UNSET',
      mold_model_id: specification.mold_model_id ?? specification.mold_model?.id,
    } : { is_active: true, default_inspection_mode: 'UNSET' })
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setFiles(specification?.image ? [{ uid: '-1', name: '产品照片', status: 'done', url: specification.image }] : [])
  }, [form, open, specification])

  const mutation = useMutation({
    mutationFn: async (values: Record<string, unknown>) => {
      const original = files[0]?.originFileObj
      const removingImage = Boolean(specification && existingImage && files.length === 0)
      if (!original && !removingImage) {
        const body = {
          ...values,
          mold_model_id: typeof values.mold_model_id === 'number' ? values.mold_model_id : null,
        } as Partial<ProductSpecification>
        return specification
          ? productSpecificationApi.update(specification.id, body)
          : productSpecificationApi.create(body)
      }
      const body = new FormData()
      Object.entries(values).forEach(([key, value]) => {
        if (value === undefined) return
        if (value === null) {
          if (key === 'mold_model_id' || key === 'pieces_per_pack') body.append(key, '')
          return
        }
        body.append(key, typeof value === 'boolean' ? String(value) : String(value))
      })
      if (original) body.append('image', original)
      if (removingImage) body.append('remove_image', 'true')
      return specification
        ? productSpecificationApi.update(specification.id, body)
        : productSpecificationApi.create(body)
    },
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['product-specifications'] }),
        queryClient.invalidateQueries({ queryKey: ['orders'] }),
        queryClient.invalidateQueries({ queryKey: ['production'] }),
        queryClient.invalidateQueries({ queryKey: ['dispatch'] }),
      ])
      message.success(specification ? '产品规格资料已更新' : '产品规格资料已创建')
      onClose()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const actualMaterialFields = <Row gutter={14}>
    <Col xs={24} sm={12}><Form.Item name="actual_material_length" label="实际切料长"><Input placeholder="例如 275 mm" maxLength={100} /></Form.Item></Col>
    <Col xs={24} sm={12}><Form.Item name="actual_cut_weight" label="实际切料重（g）" extra="大小条用大条/小条，如 13/11。订单导入不会覆盖实际值。"><Input placeholder="例如 13 或 13/11" maxLength={100} /></Form.Item></Col>
  </Row>

  return (
    <Drawer
      className="business-data-drawer"
      open={open}
      onClose={onClose}
      size={760}
      title={specification ? `编辑产品规格 · ${specification.product_name || specification.customer_product_no || specification.specification || '未命名产品'}` : '新增产品规格资料'}
      footer={<Space className="drawer-footer-actions"><Button onClick={onClose}>取消</Button><Button type="primary" loading={mutation.isPending} onClick={() => form.submit()}>保存</Button></Space>}
    >
      {specification?.source_sheet && (
        <Alert
          className="business-source-alert"
          type="info"
          showIcon
          title={`来源：${specification.source_sheet}${specification.source_row ? ` 第 ${specification.source_row} 行` : ''}`}
          description="以下字段均可在线修正；系统仍保留原始导入数据用于核对。"
        />
      )}
      {specification?.latest_unit_weight_g != null && (
        <Alert
          className="business-source-alert"
          type="success"
          showIcon
          title={`最近成品单重：${specification.latest_unit_weight_g} g/件`}
          description={specification.latest_unit_weight_measured_on ? `最后确认日期：${specification.latest_unit_weight_measured_on}；历史记录 ${specification.unit_weight_history_count || 0} 条。出货确认时会继续保留历史版本。` : '该单重来自已确认出货记录。'}
        />
      )}
      {specification && !materialFirst && <ProductStandardsPanel productId={specification.id} />}
      {!specification && <Alert type="info" title="先保存产品基本资料，再在本条产品中填写或导入硬度、线径上下限和详细工艺标准。" />}
      <Form form={form} layout="vertical" requiredMark="optional" onFinish={values => mutation.mutate(values)}>
        {materialFirst && <><div className="business-form-section">本产品实际切料（以后制卡可直接带入）</div>{actualMaterialFields}</>}
        <div className="business-form-section">基本资料</div>
        <Row gutter={14}>
          <Col xs={24} sm={12}><Form.Item name="product_name" label="产品名称" dependencies={['customer_product_no', 'specification']} rules={[{ validator: (_, value) => [value, form.getFieldValue('customer_product_no'), form.getFieldValue('specification')].some((item) => String(item || '').trim()) ? Promise.resolve() : Promise.reject(new Error('产品名称、客户产品编号、规格至少填写一项')) }]}><Input /></Form.Item></Col>
          <Col xs={24} sm={12}><Form.Item name="customer_product_no" label="客户产品编号"><Input /></Form.Item></Col>
          <Col xs={24} sm={12}><Form.Item name="specification" label="规格"><Input /></Form.Item></Col>
          <Col xs={24} sm={12}><Form.Item name="material" label="材质 / 胶料"><Input /></Form.Item></Col>
        </Row>
        <Form.Item name="default_inspection_mode" label="默认品检方式" extra="用于后道派工，现场可改分流。整模要求在产品标准内维护。">
          <Radio.Group optionType="button" buttonStyle="solid" size="large"
            options={Object.entries(inspectionModeLabels).map(([value, label]) => ({ value, label }))} />
        </Form.Item>
        <Form.Item
          name="pieces_per_pack" label="每包固定件数"
          extra="艾斯霖、华橡派工时，可填包数换算个人产出。留空也能完工，不影响出货和库存。"
          rules={[{ type: 'integer', min: 1, max: 2_147_483_647, message: '请填写每包的正整数件数，或留空' }]}
        >
          <InputNumber inputMode="numeric" controls={false} placeholder="例如 500" style={{ width: '100%' }} />
        </Form.Item>
        <Form.Item label="产品照片" extra="可选，支持 JPG、PNG、WEBP；用于记录产品外观，导入订单资料不会覆盖。">
          <Upload
            listType="picture-card"
            fileList={files}
            beforeUpload={() => false}
            accept="image/png,image/jpeg,image/webp"
            maxCount={1}
            onChange={({ fileList }) => setFiles(fileList)}
          >
            {files.length < 1 && <div><PlusOutlined /><div style={{ marginTop: 8 }}>选择照片</div></div>}
          </Upload>
        </Form.Item>

        <div className="business-form-section">上机参数</div>
        <Alert className="business-form-hint" type="info" showIcon title="原始料长和切料重可随订单资料导入更新；实际切料数据只允许人工维护，后续导入不会覆盖。" />
        <Row gutter={14}>
          <Col xs={24} sm={12}><Form.Item name="material_length" label="胶料长度 / 尺寸"><Input placeholder="保留原表写法" /></Form.Item></Col>
          <Col xs={24} sm={12}><Form.Item name="cut_weight" label="裁料重量"><Input placeholder="例如 10g、0.010kg" /></Form.Item></Col>
        </Row>
        {!materialFirst && actualMaterialFields}
        <Row gutter={14}>
          <Col xs={12} sm={6}><Form.Item name="large_strip_weight_g" label="大条条重(g)" extra="成型前排料"><Input type="number" min={0} step="0.01" /></Form.Item></Col>
          <Col xs={12} sm={6}><Form.Item name="large_strip_count" label="大条数量" extra="可留空"><Input type="number" min={1} step="1" /></Form.Item></Col>
          <Col xs={12} sm={6}><Form.Item name="small_strip_weight_g" label="小条条重(g)" extra="补料，没有可留空"><Input type="number" min={0} step="0.01" /></Form.Item></Col>
          <Col xs={12} sm={6}><Form.Item name="small_strip_count" label="小条数量" extra="补料，没有可留空"><Input type="number" min={1} step="1" /></Form.Item></Col>
          {specification?.forming_material_weight_g != null && <Col xs={24}><Typography.Text type="secondary">当前一模排料总重：{specification.forming_material_weight_g} g（只用于成型前排料参考，不代表成品重量或库存数量）</Typography.Text></Col>}
          <Col xs={24} sm={12}><Form.Item name="strip_count" label="条数 / 每批条数"><Input /></Form.Item></Col>
          <Col xs={24} sm={12}><Form.Item name="primary_curing" label="一次硫化参数"><Input placeholder="温度、时间、压力等原始内容" /></Form.Item></Col>
        </Row>

        <div className="business-form-section">二烤与模具</div>
        <Row gutter={14}>
          <Col xs={24}><Form.Item name="secondary_curing" label="二次硫化 / 二烤参数"><Input.TextArea rows={3} maxLength={1000} showCount /></Form.Item></Col>
          <Col xs={12} sm={8}><Form.Item name="total_cavities" label="总孔数"><Input /></Form.Item></Col>
          <Col xs={12} sm={8}><Form.Item name="effective_cavities" label="有效孔数"><Input /></Form.Item></Col>
          <Col xs={24} sm={8}><Form.Item name="mold_in_stock" label="模具在库情况"><Input placeholder="保留原表描述" /></Form.Item></Col>
          <Col xs={24} sm={12}>
            <Form.Item name="mold_model_id" label="关联模具型号" extra="关联模具台账中的标准型号；同型号的多副实物模具会共用此关联。">
              <Select
                allowClear
                showSearch
                optionFilterProp="label"
                loading={moldModelsQuery.isLoading}
                placeholder="按型号或产品名称搜索"
                options={(moldModelsQuery.data || []).map((model) => ({
                  value: model.id,
                  label: `${model.code} · ${model.product_name || '未填写产品名称'}`,
                  disabled: !model.is_active && model.id !== specification?.mold_model?.id,
                }))}
              />
            </Form.Item>
          </Col>
          <Col xs={24} sm={12}><Form.Item name="mold_no" label="原表模具号" extra="保留客户或历史表格中的原始写法，用于核对。"><Input /></Form.Item></Col>
          <Col xs={24} sm={12}><Form.Item name="mold_size" label="模具尺寸"><Input /></Form.Item></Col>
        </Row>
        <Form.Item name="notes" label="备注"><Input.TextArea rows={4} maxLength={2000} showCount /></Form.Item>
        <Form.Item name="is_active" label="资料状态" valuePropName="checked">
          <Switch checkedChildren="启用" unCheckedChildren="停用" />
        </Form.Item>
        <Typography.Text type="secondary">停用后历史订单和生产记录仍保留该规格，新建记录时可优先隐藏。</Typography.Text>
      </Form>
    </Drawer>
  )
}
import { WriteAccess } from './WriteAccess'
