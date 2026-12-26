import { OutboundLedger } from '../components/OutboundLedger'
import { useReadOnly } from '../access'
import { CameraOutlined, EditOutlined, InboxOutlined, MinusCircleOutlined, PlusOutlined, PrinterOutlined, QrcodeOutlined, SearchOutlined, SwapOutlined } from '@ant-design/icons'
import { Alert, App, Button, Card, Col, Descriptions, Drawer, Empty, Form, Input, InputNumber, Modal, Row, Select, Space, Statistic, Table, Tag, Typography } from 'antd'
import type { TableColumnsType } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import dayjs from 'dayjs'
import { inventoryApi, orderApi, toList } from '../api/client'
import { qualityApi } from '../api/client'
import { ThermalLocationLabel } from '../components/ThermalLocationLabel'
import { PageTitle } from '../components/PageTitle'
import { QualityQrScanner } from '../components/QualityQrScanner'
import { InventoryTopUpHistory, InventoryTopUpModal } from '../components/InventoryTopUp'
import { InventoryReturnReceipt } from '../components/InventoryReturnReceipt'
import { inventoryLocationDetailUrl, isInventoryLocationCode, normalizeInventoryLocationCode } from '../inventory'
import type { InventoryLocation, InventoryQualityStatus, MaterialRemainder, Order, QualityEmployee } from '../types'

const QUALITY_META: Record<InventoryQualityStatus, { label: string; color: string }> = {
  WAITING: { label: '待检', color: 'warning' },
  PASSED: { label: '已检合格', color: 'success' },
  FAILED: { label: '不合格', color: 'error' },
  HOLD: { label: '冻结', color: 'default' },
}
const EMPTY_LOCATIONS: InventoryLocation[] = []
const INVENTORY_SELECT_CLASS_NAMES = { popup: { root: 'inventory-select-popup' } }
const INVENTORY_SCAN_FORMATS = ['qr_code', 'code_128']

type PrintScope = 'ALL' | 'RACK' | 'CUSTOM'
type LocationScanPurpose = 'LOOKUP' | 'RECEIPT' | 'MOVE'

function qualityTag(value?: InventoryQualityStatus) {
  const meta = value ? QUALITY_META[value] : undefined
  return <Tag color={meta?.color}>{meta?.label || value || '空位'}</Tag>
}

const stockIn = (location: InventoryLocation) => location.allows_multiple_containers ? location.containers ?? [] : location.container ? [location.container] : []

export function InventoryPage({ initialLocationCode, onLocationDetailClose }: { initialLocationCode?: string; onLocationDetailClose?: () => void } = {}) {
  const readOnly = useReadOnly()
  const { message, modal } = App.useApp()
  const sourceReturn = useBusinessReturn(new URLSearchParams(window.location.search).get('return_to'), '')
  const queryClient = useQueryClient()
  const [query, setQuery] = useState('')
  const [printOpen, setPrintOpen] = useState(false)
  const [printScope, setPrintScope] = useState<PrintScope>('ALL')
  const [printRack, setPrintRack] = useState<string>()
  const [printLocationIds, setPrintLocationIds] = useState<number[]>([])
  const [labelLocations, setLabelLocations] = useState<InventoryLocation[]>([])
  const [detailLocation, setDetailLocation] = useState<InventoryLocation>()
  const [routedLocationDismissed, setRoutedLocationDismissed] = useState(false)
  const [productCorrectionTarget, setProductCorrectionTarget] = useState<NonNullable<InventoryLocation['container']>>()
  const [scanPurpose, setScanPurpose] = useState<LocationScanPurpose>()
  const [receiptOpen, setReceiptOpen] = useState(false)
  const [topUpTarget, setTopUpTarget] = useState<InventoryLocation>()
  const [outboundOpen, setOutboundOpen] = useState(false)
  const [remainderOpen, setRemainderOpen] = useState(false)
  const [remainderUseTarget, setRemainderUseTarget] = useState<MaterialRemainder>()
  const [moveTarget, setMoveTarget] = useState<{ containerId: number; containerCode: string; containerType: 'BAG' | 'BASKET'; currentLocationId: number }>()
  const [qualityTarget, setQualityTarget] = useState<InventoryLocation['container']>()
  const [receiptForm] = Form.useForm()
  const [outboundForm] = Form.useForm()
  const [qualityForm] = Form.useForm()
  const [remainderForm] = Form.useForm()
  const [remainderUseForm] = Form.useForm()
  const [moveForm] = Form.useForm()
  const [productCorrectionForm] = Form.useForm()
  const selectedProductId = Form.useWatch<number | undefined>('product_id', receiptForm)
  const receiptProductCode = Form.useWatch<string>('product_code', receiptForm)
  const receiptSpecification = Form.useWatch<string>('specification', receiptForm)
  const receiptMaterial = Form.useWatch<string>('material', receiptForm)
  const receiptQualityStatus = Form.useWatch<InventoryQualityStatus>('quality_status', receiptForm)
  const selectedQualityStatus = Form.useWatch<InventoryQualityStatus>('quality_status', qualityForm)
  const outboundLines = Form.useWatch<Array<{ container_id?: number; quantity?: number }>>('lines', outboundForm) || []
  const summaryQuery = useQuery({ queryKey: ['inventory', 'summary'], queryFn: inventoryApi.summary })
  const locationsQuery = useQuery({
    queryKey: ['inventory', 'locations'],
    queryFn: async () => toList(await inventoryApi.locations({ active: true })),
  })
  const containersQuery = useQuery({
    queryKey: ['inventory', 'containers'],
    queryFn: async () => toList(await inventoryApi.containers({ active: true, page_size: 1000 })),
  })
  const productsQuery = useQuery({
    queryKey: ['inventory', 'products'],
    queryFn: async () => toList(await inventoryApi.products({ page_size: 1000 })),
  })
  const ordersQuery = useQuery({
    queryKey: ['inventory', 'orders'],
    queryFn: async () => toList(await orderApi.list({ status: 'OPEN', page_size: 1000 })),
    enabled: outboundOpen,
  })
  const employeesQuery = useQuery({
    queryKey: ['inventory', 'inspectors'],
    queryFn: async () => toList(await qualityApi.listEmployees({ page_size: 1000 })),
    enabled: !!qualityTarget || receiptOpen,
  })
  const remaindersQuery = useQuery({
    queryKey: ['inventory', 'material-remainders'],
    queryFn: async () => toList(await inventoryApi.materialRemainders({ page_size: 1000 })),
  })
  const bootstrapMutation = useMutation({
    mutationFn: inventoryApi.bootstrap,
    onSuccess: async (result) => {
      await queryClient.invalidateQueries({ queryKey: ['inventory'] })
      message.success(`已生成 ${result.created} 个固定库位`)
    },
    onError: (error: Error) => message.error(error.message),
  })
  const receiptMutation = useMutation({
    mutationFn: inventoryApi.receipt,
    onSuccess: async () => {
      setReceiptOpen(false)
      receiptForm.resetFields()
      await queryClient.invalidateQueries({ queryKey: ['inventory'] })
      message.success('库存已直接入库，未关联订单或流程卡')
    },
    onError: (error: Error) => message.error(error.message),
  })
  const outboundMutation = useMutation({
    mutationFn: inventoryApi.outbound,
    onSuccess: async () => {
      setOutboundOpen(false)
      outboundForm.resetFields()
      await queryClient.invalidateQueries({ queryKey: ['inventory'] })
      message.success('库存出库已确认；如需登记出货，请到品检出货页面单独处理')
    },
    onError: (error: Error) => message.error(error.message),
  })
  const qualityMutation = useMutation({
    mutationFn: ({ id, body }: { id: number; body: Record<string, unknown> }) => inventoryApi.setQuality(id, body),
    onSuccess: async () => {
      setQualityTarget(undefined)
      qualityForm.resetFields()
      await queryClient.invalidateQueries({ queryKey: ['inventory'] })
      message.success('库存质量状态已更新，并保留状态变更流水')
    },
    onError: (error: Error) => message.error(error.message),
  })
  const remainderMutation = useMutation({
    mutationFn: inventoryApi.createMaterialRemainder,
    onSuccess: async () => {
      setRemainderOpen(false)
      remainderForm.resetFields()
      await queryClient.invalidateQueries({ queryKey: ['inventory', 'material-remainders'] })
      message.success('胶料余料已登记到冰箱记录')
    },
    onError: (error: Error) => message.error(error.message),
  })
  const remainderUseMutation = useMutation({
    mutationFn: ({ id, body }: { id: number; body: Record<string, unknown> }) => inventoryApi.useMaterialRemainder(id, body),
    onSuccess: async () => {
      setRemainderUseTarget(undefined)
      remainderUseForm.resetFields()
      await queryClient.invalidateQueries({ queryKey: ['inventory', 'material-remainders'] })
      message.success('胶料使用记录已保存')
    },
    onError: (error: Error) => message.error(error.message),
  })
  const moveMutation = useMutation({
    mutationFn: ({ id, body }: { id: number; body: Record<string, unknown> }) => inventoryApi.moveContainer(id, body),
    onSuccess: async () => {
      setMoveTarget(undefined)
      moveForm.resetFields()
      await queryClient.invalidateQueries({ queryKey: ['inventory'] })
      message.success('库存容器已移库，并保留移库流水')
    },
    onError: (error: Error) => message.error(error.message),
  })
  const productCorrectionMutation = useMutation({
    mutationFn: ({ id, body }: { id: number; body: Record<string, unknown> }) => inventoryApi.correctContainerProduct(id, body),
    onSuccess: async () => {
      setProductCorrectionTarget(undefined)
      setDetailLocation(undefined)
      productCorrectionForm.resetFields()
      await queryClient.invalidateQueries({ queryKey: ['inventory'] })
      message.success('库存产品资料已更正')
    },
    onError: (error: Error) => message.error(error.message),
  })

  const locations = locationsQuery.data || EMPTY_LOCATIONS
  const finishedLocations = useMemo(() => locations.filter((location) => location.rack_type !== 'FRIDGE'), [locations])
  const products = useMemo(() => productsQuery.data || [], [productsQuery.data])
  const selectedProduct = useMemo(() => products.find((item) => item.id === selectedProductId), [products, selectedProductId])
  const existingManualProduct = useMemo(() => {
    if (selectedProductId) return undefined
    const code = (receiptProductCode || '').trim()
    const specification = (receiptSpecification || '').trim()
    const material = (receiptMaterial || '').trim()
    if (!code && !specification) return undefined
    return products.find((item) => item.product_code === code
      && item.specification === specification && item.material === material)
  }, [products, selectedProductId, receiptProductCode, receiptSpecification, receiptMaterial])
  const rackCodes = useMemo(() => [...new Set(finishedLocations.map((location) => location.rack_code))], [finishedLocations])
  const routedLocationCode = normalizeInventoryLocationCode(initialLocationCode || new URLSearchParams(window.location.search).get('location_code') || '')
  const routedLocation = routedLocationCode && !routedLocationDismissed ? finishedLocations.find((item) => item.code === routedLocationCode) : undefined
  // Keep an open drawer bound to fresh query data, not the clicked snapshot.
  const activeDetailLocation = detailLocation ? finishedLocations.find((item) => item.id === detailLocation.id) : routedLocation
  const visibleLocations = useMemo(() => {
    const needle = query.trim().toLowerCase()
    if (!needle) return finishedLocations
    return finishedLocations.filter((location) => {
      return location.code.toLowerCase().includes(needle)
        || stockIn(location).some((item) => [item.container_code, item.product_code, item.product_name,
          item.specification, item.material, item.source_return_no].some((value) => value?.toLowerCase().includes(needle)))
    })
  }, [finishedLocations, query])
  const grouped = useMemo(() => {
    const result = new Map<string, InventoryLocation[]>()
    visibleLocations.forEach((location) => {
      const rows = result.get(location.rack_code) || []
      rows.push(location)
      result.set(location.rack_code, rows)
    })
    return [...result.entries()]
  }, [visibleLocations])
  const outboundContainers = (containersQuery.isError ? [] : containersQuery.data || [])
    .filter((item) => item.status === 'ACTIVE' && item.quantity > 0 && item.batch.quality_status !== 'HOLD')
  const containerOptions = outboundContainers.map((item) => ({ value: item.id,
    label: `${item.location_code || ''} ${item.container_code} · ${item.batch.product.specification || item.batch.product.product_name} · ${QUALITY_META[item.batch.quality_status].label} · 可出 ${item.quantity}${item.batch.customer_only ? ` · 仅供 ${item.batch.customer_only}` : ''}` }))
  const orderOptions = (ordersQuery.data || []).map((order: Order) => ({ value: order.id, label: `${order.order_no}${order.item_no ? ` / ${order.item_no}` : ''} · ${order.specification}` }))
  const moveLocationOptions = moveTarget ? finishedLocations.filter((location) => location.id !== moveTarget.currentLocationId && !location.container && (moveTarget.containerType === 'BASKET' ? location.allows_basket : location.allows_bag)).map((location) => ({ value: location.id, label: `${location.code}${location.allows_basket ? ' · 可放筐/袋' : ' · 袋位'}` })) : []

  const selectReceiptProduct = (productId?: number) => {
    const product = products.find((item) => item.id === productId)
    if (!product) {
      receiptForm.setFieldsValue({ product_id: undefined, product_code: '', product_name: '', specification: '', material: '', unit_weight_g: null })
      return
    }
    receiptForm.setFieldsValue({
      product_id: product.id,
      product_code: product.product_code || '',
      product_name: product.product_name || '',
      specification: product.specification || '',
      material: product.material || '',
      unit_weight_g: product.effective_unit_weight_g ?? product.latest_quality_unit_weight_g ?? product.unit_weight_g ?? null,
    })
  }

  const closeLocationDetail = () => {
    setDetailLocation(undefined)
    setRoutedLocationDismissed(true)
    onLocationDetailClose?.()
  }

  const fillProductCorrectionForm = (productId?: number) => {
    const product = productId
      ? products.find((item) => item.id === productId)
      : products.find((item) => item.id === productCorrectionTarget?.product_id)
    productCorrectionForm.setFieldsValue({
      replacement_product_id: productId,
      product_code: product?.product_code ?? productCorrectionTarget?.product_code ?? '',
      product_name: product?.product_name ?? productCorrectionTarget?.product_name ?? '',
      specification: product?.specification ?? productCorrectionTarget?.specification ?? '',
      material: product?.material ?? productCorrectionTarget?.material ?? '',
      unit_weight_g: product
        ? product.effective_unit_weight_g ?? product.latest_quality_unit_weight_g ?? product.unit_weight_g ?? null
        : productCorrectionTarget?.unit_weight_g ?? null,
    })
  }

  const openProductCorrection = (target: NonNullable<InventoryLocation['container']>) => {
    setProductCorrectionTarget(target)
    const product = products.find((item) => item.id === target.product_id)
    productCorrectionForm.setFieldsValue({
      replacement_product_id: undefined,
      product_code: product?.product_code ?? target.product_code ?? '',
      product_name: product?.product_name ?? target.product_name ?? '',
      specification: product?.specification ?? target.specification ?? '',
      material: product?.material ?? target.material ?? '',
      unit_weight_g: product?.effective_unit_weight_g ?? product?.latest_quality_unit_weight_g ?? product?.unit_weight_g ?? target.unit_weight_g ?? null,
      reason: '',
    })
  }

  const handleLocationScan = async (rawCode: string) => {
    const code = normalizeInventoryLocationCode(rawCode)
    const location = finishedLocations.find((item) => item.code === code)
    if (!location) throw new Error(`系统中不存在库位 ${code}`)
    if (scanPurpose === 'RECEIPT') {
      if (location.container) throw new Error(`${code} 已放置 ${location.container.container_code}，不能重复入库`)
      receiptForm.setFieldValue('location_id', location.id)
      message.success(`已选择入库库位 ${code}`)
    } else if (scanPurpose === 'MOVE') {
      if (!moveTarget) throw new Error('请先选择需要移库的库存容器')
      const allowed = moveLocationOptions.some((option) => option.value === location.id)
      if (!allowed) throw new Error(`${code} 不是当前容器可用的空库位`)
      moveForm.setFieldValue('location_id', location.id)
      message.success(`已选择目标库位 ${code}`)
    } else {
      setDetailLocation(location)
    }
    return true
  }

  const startLabelPrint = () => {
    if (locationsQuery.isFetching || locationsQuery.isError) return
    let selected: InventoryLocation[] = []
    if (printScope === 'ALL') selected = finishedLocations
    if (printScope === 'RACK') selected = finishedLocations.filter((location) => location.rack_code === printRack)
    if (printScope === 'CUSTOM') selected = finishedLocations.filter((location) => printLocationIds.includes(location.id))
    if (!selected.length) {
      message.warning('请至少选择一个需要打印的库位。')
      return
    }
    setLabelLocations(selected)
    setPrintOpen(false)
    const previousStyle = document.getElementById('inventory-print-page-style')
    previousStyle?.remove()
    const style = document.createElement('style')
    style.id = 'inventory-print-page-style'
    style.textContent = '@page { size: 70mm 50mm; margin: 0; }'
    document.head.appendChild(style)
    const cleanup = () => style.remove()
    window.addEventListener('afterprint', cleanup, { once: true })
    window.setTimeout(() => window.print(), 120)
  }

  const openQuality = (target: NonNullable<InventoryLocation['container']>) => {
    setQualityTarget(target)
    qualityForm.setFieldsValue({
      quality_status: target.quality_status,
      inspector_id: target.inspector_id ?? undefined,
      inspected_on: target.inspected_on || (target.quality_status === 'PASSED' ? dayjs().format('YYYY-MM-DD') : undefined),
    })
  }

  const openMove = (location: InventoryLocation) => {
    if (!location.container) return
    setMoveTarget({ containerId: location.container.id, containerCode: location.container.container_code, containerType: location.container.container_type, currentLocationId: location.id })
    moveForm.resetFields()
  }

  const openOutbound = (target?: NonNullable<InventoryLocation['container']>) => {
    outboundForm.resetFields()
    if (target) outboundForm.setFieldsValue({ lines: [{ container_id: target.id }] })
    setOutboundOpen(true)
  }

  const locationColumns: TableColumnsType<InventoryLocation> = [
    { title: '库位', dataIndex: 'code', width: 140 },
    { title: '容器', key: 'container', width: 130, render: (_, row) => row.allows_multiple_containers ? `${stockIn(row).length} 批` : row.container?.container_code || '空位' },
    { title: '产品 / 规格', key: 'product', width: 230, render: (_, row) => row.container ? <span>{row.container.product_name || row.container.product_code || '-'}<br /><Typography.Text type="secondary">{row.container.specification || '-'} · {row.container.material || '-'}</Typography.Text></span> : '-' },
    { title: '数量', key: 'quantity', width: 100, render: (_, row) => row.allows_multiple_containers ? stockIn(row).reduce((sum, item) => sum + item.quantity, 0) : row.container?.quantity ?? '-' },
    { title: '质量状态', key: 'quality', width: 110, render: (_, row) => row.allows_multiple_containers ? '见各批' : qualityTag(row.container?.quality_status) },
    { title: '批次品检员', key: 'inspector', width: 120, render: (_, row) => row.container?.inspector_name || '未登记' },
    { title: '操作', key: 'actions', width: 380, render: (_, row) => <Space size={0} wrap><Button type="link" size="small" onClick={() => setDetailLocation(row)}>查看</Button>{row.container ? <><Button disabled={readOnly} type="link" size="small" onClick={() => setTopUpTarget(row)}>追加入库</Button><Button disabled={readOnly} type="link" size="small" onClick={() => openProductCorrection(row.container!)}>改产品资料</Button><Button disabled={readOnly} type="link" size="small" onClick={() => openQuality(row.container!)}>改质量状态</Button><Button disabled={readOnly} type="link" size="small" onClick={() => openMove(row)}>移库</Button></> : null}</Space> },
  ]

  const submitReceipt = async () => {
    const values = await receiptForm.validateFields().catch(() => undefined)
    if (!values) return
    const productId = values.product_id
    const matchedProduct = selectedProduct || existingManualProduct
    const previousWeight = Number(matchedProduct?.effective_unit_weight_g ?? matchedProduct?.latest_quality_unit_weight_g ?? matchedProduct?.unit_weight_g)
    const nextWeight = Number(values.unit_weight_g)
    if (matchedProduct && Number.isFinite(previousWeight) && previousWeight > 0 && Number.isFinite(nextWeight) && nextWeight > 0 && previousWeight !== nextWeight) {
      const confirmed = await new Promise<boolean>((resolve) => modal.confirm({
        title: '确认更新产品默认单重',
        content: `原单重 ${previousWeight}g，本次填写 ${nextWeight}g。确认入库后，新单重会保存到品检出货的产品单重历史，并成为以后出货的默认值。`,
        okText: '确认并入库',
        cancelText: '返回检查',
        onOk: () => resolve(true),
        onCancel: () => resolve(false),
      }))
      if (!confirmed) return
    }
    const body: Record<string, unknown> = {
      ...values,
      product_id: productId || undefined,
      product: productId ? undefined : {
        product_code: values.product_code || '',
        product_name: values.product_name || '',
        specification: values.specification || '',
        material: values.material || '',
        unit_weight_g: values.unit_weight_g || undefined,
      },
    }
    delete body.product_code
    delete body.product_name
    delete body.specification
    delete body.material
    receiptMutation.mutate(body)
  }

  const submitOutbound = async () => {
    if (readOnly || outboundMutation.isPending) return
    const values = await outboundForm.validateFields().catch(() => undefined)
    if (!values) return
    outboundMutation.mutate({
      outbound_no: values.outbound_no || undefined,
      order_id: values.order_id || undefined,
      shipment_ref: values.shipment_ref || '',
      note: values.note || '',
      lines: values.lines,
    })
  }

  const submitQuality = async () => {
    if (!qualityTarget) return
    const values = await qualityForm.validateFields().catch(() => undefined)
    if (!values) return
    qualityMutation.mutate({ id: qualityTarget.id, body: { ...values, inspector_id: values.inspector_id ?? null, inspected_on: values.inspected_on || null } })
  }

  const submitRemainder = async () => {
    const values = await remainderForm.validateFields().catch(() => undefined)
    if (!values) return
    remainderMutation.mutate({
      material: values.material,
      weight_kg: values.weight_kg,
      stored_on: values.stored_on || undefined,
      fridge_code: 'F01-冰箱',
      note: values.note || '',
    })
  }

  const submitRemainderUse = async () => {
    if (!remainderUseTarget) return
    const values = await remainderUseForm.validateFields().catch(() => undefined)
    if (!values) return
    remainderUseMutation.mutate({ id: remainderUseTarget.id, body: { weight_kg: values.weight_kg, note: values.note || '' } })
  }

  const submitMove = async () => {
    if (!moveTarget) return
    const values = await moveForm.validateFields().catch(() => undefined)
    if (!values) return
    moveMutation.mutate({ id: moveTarget.containerId, body: { location_id: values.location_id, reason: values.reason || '' } })
  }

  const submitProductCorrection = async () => {
    if (!productCorrectionTarget) return
    const values = await productCorrectionForm.validateFields().catch(() => undefined)
    if (!values) return
    productCorrectionMutation.mutate({ id: productCorrectionTarget.id, body: values })
  }

  const remainderColumns: TableColumnsType<MaterialRemainder> = [
    { title: '胶料材质', dataIndex: 'material', width: 180 },
    { title: '原始重量(kg)', dataIndex: 'weight_kg', width: 125 },
    { title: '剩余重量(kg)', dataIndex: 'remaining_weight_kg', width: 125, render: (value) => <Typography.Text strong>{value}</Typography.Text> },
    { title: '入冰箱时间', dataIndex: 'stored_on', width: 180, render: (value) => new Date(value).toLocaleString('zh-CN', { hour12: false }) },
    { title: '记录人', dataIndex: 'created_by_name', width: 110 },
    { title: '备注', dataIndex: 'note', ellipsis: true },
    { title: '操作', key: 'actions', width: 100, render: (_, row) => Number(row.remaining_weight_kg) > 0 ? <Button disabled={readOnly} type="link" size="small" onClick={() => { setRemainderUseTarget(row); remainderUseForm.resetFields() }}>登记使用</Button> : <Typography.Text type="secondary">已用完</Typography.Text> },
  ]

  return (
    <div className="page-container inventory-page">
      <PageTitle
        title="成品库存"
        description="成品和暂存库存均可直接入库、人工选取出库；流程卡仍在品检出货页面单独扫描，不会重复扣减库存。"
        extra={<Space wrap className="inventory-actions"><OutboundLedger readOnly={readOnly} /><Button icon={<QrcodeOutlined />} onClick={() => setScanPurpose('LOOKUP')}>扫码查库位</Button><Button icon={<PrinterOutlined />} onClick={() => setPrintOpen(true)}>打印库位标签</Button><Button disabled={readOnly} icon={<SwapOutlined />} onClick={() => openOutbound()}>库存出库</Button><Button disabled={readOnly} type="primary" icon={<InboxOutlined />} onClick={() => setReceiptOpen(true)}>直接入库</Button></Space>}
      />

      {sourceReturn && <Button href={sourceReturn}>返回待办筛选</Button>}
      <InventoryReturnReceipt enabled={!readOnly} onSaved={() => void queryClient.invalidateQueries({ queryKey: ['inventory'] })} />
      {summaryQuery.isError && <Alert type="error" title="库存汇总读取失败" action={<Button onClick={() => void summaryQuery.refetch()}>重试汇总</Button>} />}
      <Row gutter={[12, 12]} className="inventory-stats">
        <Col xs={12} sm={6}><Card><Statistic title="库存总量" value={summaryQuery.isSuccess ? summaryQuery.data.total_quantity : '读取中/失败'} suffix="件" /></Card></Col>
        <Col xs={12} sm={6}><Card><Statistic title="已检可用" value={summaryQuery.isSuccess ? summaryQuery.data.available_quantity : '读取中/失败'} suffix="件" /></Card></Col>
        <Col xs={12} sm={6}><Card><Statistic title="待检库存" value={summaryQuery.isSuccess ? summaryQuery.data.waiting_inspection_quantity : '读取中/失败'} suffix="件" /></Card></Col>
        <Col xs={12} sm={6}><Card><Statistic title="不合格库存" value={summaryQuery.isSuccess ? summaryQuery.data.failed_quantity ?? 0 : '读取中/失败'} suffix="件" /></Card></Col>
        <Col xs={12} sm={6}><Card><Statistic title="冻结库存" value={summaryQuery.isSuccess ? summaryQuery.data.held_quantity ?? 0 : '读取中/失败'} suffix="件" /></Card></Col>
        <Col xs={12} sm={6}><Card><Statistic title="占用库位" value={summaryQuery.isSuccess ? `${summaryQuery.data.occupied_locations} / ${summaryQuery.data.location_count}` : summaryQuery.isError ? '读取失败' : '读取中'} /></Card></Col>
      </Row>

      {locationsQuery.isError && <Alert type="error" showIcon message="库位读取失败，不能据此判断为空库位" action={<Button onClick={() => void locationsQuery.refetch()}>重新读取</Button>} style={{ marginBottom: 16 }} />}
      {!finishedLocations.length && !locationsQuery.isLoading && !locationsQuery.isError ? <Card><Empty description="还没有初始化库存固定库位"><Button disabled={readOnly} type="primary" onClick={() => bootstrapMutation.mutate()} loading={bootstrapMutation.isPending}>初始化 K01-K09 库位</Button></Empty></Card> : null}

      <Card className="inventory-map-card">
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Input allowClear prefix={<SearchOutlined />} placeholder="搜索位置、产品、规格、材质或容器编号" value={query} onChange={(event) => setQuery(event.target.value)} />
          <div className="inventory-map-grid">
            {grouped.map(([rack, items]) => {
              const sorted = [...items].sort((a, b) => (b.level_no || 0) - (a.level_no || 0) || (a.position_no || 0) - (b.position_no || 0))
              return <Card key={rack} size="small" title={`${rack} · ${items[0]?.allows_multiple_containers ? '大铁框（单格分批）' : items[0]?.rack_type === 'SMALL' ? '小货架（袋位）' : '大货架（筐/袋位）'}`} className="inventory-rack-card">
                <div className="inventory-location-grid">
                  {sorted.map((location) => <button type="button" key={location.id} onClick={() => setDetailLocation(location)} className={`inventory-location-tile ${stockIn(location).length ? 'occupied' : 'empty'} ${location.container?.quality_status?.toLowerCase() || ''}`}>
                    <strong>{location.code}</strong>
                    {location.allows_multiple_containers && stockIn(location).length ? <span>{stockIn(location).length} 批 · {stockIn(location).reduce((sum, item) => sum + item.quantity, 0)} 件</span> : location.container ? <><span>{location.container.product_code || location.container.product_name || '未命名产品'}</span><span className="inventory-tile-quantity">{location.container.quantity} 件</span>{qualityTag(location.container.quality_status)}</> : <Typography.Text type="secondary">空位</Typography.Text>}
                  </button>)}
                </div>
              </Card>
            })}
          </div>
        </Space>
      </Card>

      <Card title="当前容器明细" className="inventory-table-card">
        <Table rowKey="id" size="small" loading={locationsQuery.isLoading} dataSource={visibleLocations} columns={locationColumns} pagination={{ pageSize: 20, showSizeChanger: true }} scroll={{ x: 1210 }} />
      </Card>

      <Card
        title="冰箱胶料余料"
        className="inventory-table-card"
        extra={<Button disabled={readOnly} type="primary" size="small" onClick={() => { remainderForm.setFieldsValue({ stored_on: new Date().toISOString().slice(0, 16) }); setRemainderOpen(true) }}>登记余料</Button>}
      >
        <Alert type="info" showIcon message="这里只记录订单剩余胶料的重量和使用流水，不占用成品货架库位。" style={{ marginBottom: 12 }} />
        <Table rowKey="id" size="small" loading={remaindersQuery.isLoading} dataSource={remaindersQuery.data || []} columns={remainderColumns} pagination={{ pageSize: 8 }} scroll={{ x: 900 }} locale={{ emptyText: '暂无冰箱胶料记录' }} />
      </Card>

      <div className="inventory-label-sheet print-thermal" aria-hidden="true">
        {labelLocations.map((location) => <ThermalLocationLabel key={location.id} kind="inventory" code={location.code} detailUrl={inventoryLocationDetailUrl(location.code)} />)}
      </div>

      <Modal className="inventory-modal" title="打印70×50mm热敏库位标签" open={printOpen} onCancel={() => setPrintOpen(false)} onOk={startLabelPrint} okText="打开打印窗口" okButtonProps={{ disabled: locationsQuery.isFetching || locationsQuery.isError }}>
        {locationsQuery.isError && <Alert type="error" title="库位读取失败" action={<Button onClick={() => void locationsQuery.refetch()}>重试</Button>} />}
        <Alert type="info" showIcon message="标签含库位编号、Code 128条形码和可直接打开库位详情的二维码。" style={{ marginBottom: 16 }} />
        <Form layout="vertical">
          <Form.Item label="标签规格"><Typography.Text strong>70×50mm · 每次打印一张</Typography.Text></Form.Item>
          <Form.Item label="打印范围"><Select value={printScope} onChange={setPrintScope} options={[{ value: 'ALL', label: locationsQuery.isFetching ? '全部库位（正在读取…）' : locationsQuery.isError ? '全部库位（读取失败）' : `全部库位（${finishedLocations.length}张）` }, { value: 'RACK', label: '按货架打印' }, { value: 'CUSTOM', label: '勾选库位补打' }]} /></Form.Item>
          {printScope === 'RACK' && <Form.Item label="选择货架" required><Select value={printRack} onChange={setPrintRack} placeholder="请选择K01-K09" options={rackCodes.map((code) => ({ value: code, label: `${code}（${finishedLocations.filter((item) => item.rack_code === code).length}张）` }))} /></Form.Item>}
          {printScope === 'CUSTOM' && <Form.Item label="选择需要补打的库位" required><Select mode="multiple" showSearch optionFilterProp="label" classNames={INVENTORY_SELECT_CLASS_NAMES} value={printLocationIds} onChange={setPrintLocationIds} placeholder="可选择一个或多个库位" options={finishedLocations.map((location) => ({ value: location.id, label: `${location.code} · ${location.label}` }))} /></Form.Item>}
        </Form>
      </Modal>

      <Drawer className="inventory-location-detail" aria-label={`库位详情${activeDetailLocation ? ` · ${activeDetailLocation.code}` : ''}`} title={`库位详情${activeDetailLocation ? ` · ${activeDetailLocation.code}` : ''}`} open={!!activeDetailLocation} onClose={closeLocationDetail} width={480}>
        {activeDetailLocation && <>
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="库位编号"><Typography.Text copyable strong>{activeDetailLocation.code}</Typography.Text></Descriptions.Item>
            <Descriptions.Item label="位置说明">{activeDetailLocation.label || `${activeDetailLocation.rack_code} 第${activeDetailLocation.level_no}层 第${activeDetailLocation.position_no}位`}</Descriptions.Item>
            <Descriptions.Item label="允许容器">{activeDetailLocation.allows_basket ? '筐、袋' : '袋'}</Descriptions.Item>
            <Descriptions.Item label="当前状态">{activeDetailLocation.allows_multiple_containers ? <Tag>{stockIn(activeDetailLocation).length} 批</Tag> : activeDetailLocation.container ? qualityTag(activeDetailLocation.container.quality_status) : <Tag>空位</Tag>}</Descriptions.Item>
          </Descriptions>
          {activeDetailLocation.allows_multiple_containers && stockIn(activeDetailLocation).length > 0 && <Space direction="vertical" style={{ width: '100%', marginTop: 16 }}>
            {stockIn(activeDetailLocation).map((item) => <Card size="small" key={item.id} title={item.batch_no}>
              <Space direction="vertical" size={4}>
                <Typography.Text>{item.specification} / {item.material} · {item.quantity.toLocaleString()} 件</Typography.Text>
                <Typography.Text type="secondary">{item.container_code}{item.source_return_no ? ` · ${item.source_return_no}` : ''}</Typography.Text>
                <Space>{qualityTag(item.quality_status)}{item.customer_only && <Tag color="orange">仅供 {item.customer_only}，出货前核对客规</Tag>}</Space>
                <Space wrap>
                  {item.quality_status !== 'HOLD' && <Button disabled={readOnly} onClick={() => { closeLocationDetail(); openOutbound(item) }}>此批出库</Button>}
                  <Button disabled={readOnly} onClick={() => openQuality(item)}>更新此批质量状态</Button>
                  <Button disabled={readOnly} onClick={() => openMove({ ...activeDetailLocation, container: item })}>此批移库</Button>
                </Space>
              </Space>
            </Card>)}
          </Space>}
          {activeDetailLocation.container ? <Descriptions bordered size="small" column={1} style={{ marginTop: 16 }}>
            <Descriptions.Item label="产品">{activeDetailLocation.container.product_name || activeDetailLocation.container.product_code || '-'}</Descriptions.Item>
            <Descriptions.Item label="规格 / 材质">{activeDetailLocation.container.specification || '-'} / {activeDetailLocation.container.material || '-'}</Descriptions.Item>
            <Descriptions.Item label="库存数量"><Typography.Text strong>{activeDetailLocation.container.quantity} 件</Typography.Text></Descriptions.Item>
            <Descriptions.Item label="成品单重">{activeDetailLocation.container.unit_weight_g ? `${Number(activeDetailLocation.container.unit_weight_g)} g` : '未记录'}</Descriptions.Item>
            <Descriptions.Item label="容器">{activeDetailLocation.container.container_code} · {activeDetailLocation.container.container_type === 'BASKET' ? '筐' : '袋'}</Descriptions.Item>
            <Descriptions.Item label="库存批次">{activeDetailLocation.container.batch_no}</Descriptions.Item>
            <Descriptions.Item label="批次品检员">{activeDetailLocation.container.inspector_name || '未登记'}（追加部分见本次入库记录）</Descriptions.Item>
            <Descriptions.Item label="首次入库日期">{activeDetailLocation.container.received_on || '-'}</Descriptions.Item>
          </Descriptions> : stockIn(activeDetailLocation).length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前为空库位"><Button disabled={readOnly} type="primary" icon={<InboxOutlined />} onClick={() => { receiptForm.setFieldValue('location_id', activeDetailLocation.id); closeLocationDetail(); setReceiptOpen(true) }}>在此库位入库</Button></Empty>}
          {activeDetailLocation.container && <>
            {activeDetailLocation.container.quality_status !== 'PASSED' && <Alert style={{ marginTop: 16 }} type="warning" showIcon message={activeDetailLocation.container.quality_status === 'HOLD' ? '当前库存已冻结' : '暂存库存可按实际需要出库'} description={activeDetailLocation.container.quality_status === 'HOLD' ? '请先核实并解除冻结后再出库；移库不改变质量状态。' : '待检、不合格库存无需改成合格即可人工出库。出库保留原质量状态，不代表检验合格，也不会自动登记客户出货。'} />}
            <Space direction="vertical" className="inventory-detail-actions" style={{ width: '100%', marginTop: 16 }}>
              <Button disabled={readOnly} block icon={<PlusOutlined />} onClick={() => setTopUpTarget(activeDetailLocation)}>追加入库</Button>
              <Button disabled={readOnly} block type="primary" onClick={() => openQuality(activeDetailLocation.container!)}>更新质量状态</Button>
              <Button disabled={readOnly} block icon={<SwapOutlined />} onClick={() => openMove(activeDetailLocation)}>移库</Button>
              {activeDetailLocation.container.quality_status !== 'HOLD' && <Button disabled={readOnly} block onClick={() => openOutbound(activeDetailLocation.container!)}>办理出库</Button>}
              <Button disabled={readOnly} block icon={<EditOutlined />} onClick={() => openProductCorrection(activeDetailLocation.container!)}>更正产品资料</Button>
            </Space>
            <InventoryTopUpHistory key={activeDetailLocation.container.id} containerId={activeDetailLocation.container.id} />
          </>}
        </>}
      </Drawer>

      <InventoryTopUpModal target={topUpTarget} onClose={() => { setTopUpTarget(undefined); void queryClient.invalidateQueries({ queryKey: ['inventory'] }) }} />

      <Modal className="inventory-modal" title="库存直接入库" open={receiptOpen} onCancel={() => setReceiptOpen(false)} okButtonProps={{ disabled: readOnly }} onOk={() => void submitReceipt()} confirmLoading={receiptMutation.isPending} width={720} okText="确认入库">
        <Alert type="info" showIcon message="本表单不需要订单或流程卡；库存批次由系统生成，可手工填写现场批次号。" style={{ marginBottom: 16 }} />
        <Form form={receiptForm} layout="vertical" initialValues={{ quality_status: 'WAITING', container_type: 'BAG', bag_count: 1 }}>
          <Form.Item label="已有产品" name="product_id"><Select allowClear showSearch optionFilterProp="label" classNames={INVENTORY_SELECT_CLASS_NAMES} onChange={selectReceiptProduct} placeholder="选择后自动带出产品资料和最新单重" options={products.map((item) => ({ value: item.id, label: `${item.product_code || item.product_name || '-'} · ${item.specification} · ${item.material || '-'}` }))} /></Form.Item>
          <Row gutter={12}><Col xs={24} sm={12}><Form.Item label="产品编号" name="product_code"><Input readOnly={!!selectedProductId} /></Form.Item></Col><Col xs={24} sm={12}><Form.Item label="产品名称" name="product_name"><Input readOnly={!!selectedProductId} /></Form.Item></Col></Row>
          <Row gutter={12}><Col xs={24} sm={12}><Form.Item label="规格" name="specification"><Input readOnly={!!selectedProductId} /></Form.Item></Col><Col xs={24} sm={12}><Form.Item label="材质" name="material"><Input readOnly={!!selectedProductId} /></Form.Item></Col></Row>
          {existingManualProduct && <Alert
            type={existingManualProduct.is_active ? 'info' : 'warning'} showIcon
            message={`已找到已有产品：${existingManualProduct.specification || existingManualProduct.product_code} · ${existingManualProduct.material || '未填材质'}`}
            description={existingManualProduct.is_active
              ? <><div>本次入库会复用已有产品资料，另建库存批次，不会重复建档。</div><Button size="small" onClick={() => selectReceiptProduct(existingManualProduct.id)} style={{ marginTop: 8 }}>带入已有产品资料和单重</Button></>
              : '该产品资料已停用，请先确认产品资料后再入库。'}
            style={{ marginBottom: 16 }}
          />}
          <Row gutter={12}><Col xs={24} sm={8}><Form.Item label="成品单重(g)" name="unit_weight_g" extra={selectedProductId ? '自动带出品检出货最近确认的单重；修改后会写入同一单重历史。' : '可选填；能唯一匹配产品规格资料时会同步到品检出货。'}><InputNumber min={0.00001} precision={5} style={{ width: '100%' }} /></Form.Item></Col><Col xs={24} sm={8}><Form.Item label="容器类型" name="container_type" rules={[{ required: true }]}><Select options={[{ value: 'BAG', label: '袋' }, { value: 'BASKET', label: '筐' }]} /></Form.Item></Col><Col xs={24} sm={8}><Form.Item label="库位" required><div className="inventory-scan-field"><Form.Item name="location_id" noStyle rules={[{ required: true, message: '请选择库位' }]}><Select showSearch optionFilterProp="label" classNames={INVENTORY_SELECT_CLASS_NAMES} options={finishedLocations.filter((item) => !item.container).map((item) => ({ value: item.id, label: `${item.code}${item.allows_basket ? ' · 可放筐/袋' : ' · 袋位'}` }))} /></Form.Item><Button aria-label="扫描入库库位" icon={<CameraOutlined />} onClick={() => setScanPurpose('RECEIPT')}>扫码</Button></div></Form.Item></Col></Row>
          <Row gutter={12}><Col xs={24} sm={8}><Form.Item label="总数量（件）" name="quantity" rules={[{ required: true, type: 'number', min: 1 }]}><InputNumber min={1} precision={0} style={{ width: '100%' }} /></Form.Item></Col><Col xs={24} sm={8}><Form.Item label="筐内/容器袋数" name="bag_count"><InputNumber min={1} precision={0} style={{ width: '100%' }} /></Form.Item></Col><Col xs={24} sm={8}><Form.Item label="每袋数量" name="pieces_per_bag"><InputNumber min={1} precision={0} style={{ width: '100%' }} /></Form.Item></Col></Row>
          <Row gutter={12}><Col xs={24} sm={6}><Form.Item label="质量状态" name="quality_status" rules={[{ required: true }]}><Select options={Object.entries(QUALITY_META).map(([value, meta]) => ({ value, label: meta.label }))} /></Form.Item></Col><Col xs={24} sm={12}><Form.Item label="品检员（已检时必填）" name="inspector_id" rules={[{ required: receiptQualityStatus === 'PASSED', message: '已检合格必须选择品检员' }]}><Select allowClear showSearch optionFilterProp="label" classNames={INVENTORY_SELECT_CLASS_NAMES} loading={employeesQuery.isLoading} options={(employeesQuery.data || []).filter((employee: QualityEmployee) => employee.is_active !== false).map((employee: QualityEmployee) => ({ value: employee.id, label: `${employee.employee_no} · ${employee.name}` }))} /></Form.Item></Col><Col xs={24} sm={6}><Form.Item label="库存批次号" name="batch_no"><Input placeholder="留空自动生成" /></Form.Item></Col></Row>
          <Form.Item label="来源说明" name="source_note"><Input.TextArea rows={2} placeholder="例如：前批生产剩余、现场期初盘点" /></Form.Item>
        </Form>
      </Modal>

      <Modal className="inventory-modal" title="库存出库" open={outboundOpen} onCancel={() => setOutboundOpen(false)} okButtonProps={{ disabled: readOnly }} onOk={() => void submitOutbound()} confirmLoading={outboundMutation.isPending} width={620} okText="确认出库">
        <Alert type="info" showIcon message="合格、待检、不合格库存均可人工出库，保留原质量状态；冻结库存需先解除冻结。这里只扣库存，不自动登记客户出货或改变订单交付数量。" style={{ marginBottom: 16 }} />
        {containersQuery.isError && <Alert type="error" showIcon message="库存容器读取失败，请重新读取后再选择出库" action={<Button onClick={() => void containersQuery.refetch()}>重新读取</Button>} style={{ marginBottom: 16 }} />}
        <Form form={outboundForm} layout="vertical" initialValues={{ lines: [{}] }}>
          <Form.List name="lines">
            {(fields, { add, remove }) => <Space direction="vertical" size={8} style={{ width: '100%' }}>
              {fields.map(({ key, name, ...restField }) => {
                const selected = outboundContainers.find((item) => item.id === outboundLines[name]?.container_id)
                return <Row gutter={8} key={key} align="middle" role="group" aria-label={`出库第${name + 1}项`} className="inventory-outbound-line">
                  <Col xs={24} sm={12}><Form.Item {...restField} label="出库容器" name={[name, 'container_id']} rules={[{ required: true, message: '请选择容器' }]}><Select showSearch optionFilterProp="label" classNames={INVENTORY_SELECT_CLASS_NAMES} loading={containersQuery.isFetching} options={containerOptions} onChange={() => outboundForm.setFieldValue(['lines', name, 'quantity'], undefined)} /></Form.Item></Col>
                  <Col xs={21} sm={10}><Form.Item label="出库数量（件）" required>
                    <div className="inventory-outbound-quantity">
                      <Form.Item {...restField} noStyle name={[name, 'quantity']} rules={[
                        { required: true, type: 'number', min: 1, message: '请填写大于0的出库数量' },
                        { validator: (_, value) => value && (!selected || value > selected.quantity) ? Promise.reject(new Error(selected ? `当前最多可出 ${selected.quantity} 件` : '请重新选择当前在库容器')) : Promise.resolve() },
                      ]}><InputNumber aria-label="出库数量（件）" min={1} max={selected?.quantity} precision={0} /></Form.Item>
                      <Button disabled={readOnly || outboundMutation.isPending || containersQuery.isFetching || !selected} onClick={() => { if (selected) outboundForm.setFieldValue(['lines', name, 'quantity'], selected.quantity) }}>全部出库</Button>
                    </div>
                  </Form.Item></Col>
                  <Col xs={3} sm={2}>{fields.length > 1 ? <Button type="text" danger icon={<MinusCircleOutlined />} aria-label="移除出库行" onClick={() => remove(name)} /> : null}</Col>
                </Row>
              })}
              <Button type="dashed" block icon={<PlusOutlined />} onClick={() => add()}>添加另一个容器</Button>
            </Space>}
          </Form.List>
          <Row gutter={12}><Col xs={24} sm={12}><Form.Item label="关联订单（可选）" name="order_id"><Select allowClear showSearch optionFilterProp="label" classNames={INVENTORY_SELECT_CLASS_NAMES} loading={ordersQuery.isLoading} options={orderOptions} /></Form.Item></Col><Col xs={24} sm={12}><Form.Item label="出库单号" name="outbound_no"><Input placeholder="留空自动生成" /></Form.Item></Col></Row>
          <Form.Item label="装车/出货参考号" name="shipment_ref"><Input /></Form.Item>
          <Form.Item label="备注" name="note"><Input.TextArea rows={2} /></Form.Item>
        </Form>
      </Modal>

      <Modal className="inventory-modal" title={`更新库存质量状态${qualityTarget ? ` · ${qualityTarget.container_code}` : ''}`} open={!!qualityTarget} onCancel={() => setQualityTarget(undefined)} okButtonProps={{ disabled: readOnly }} onOk={() => void submitQuality()} confirmLoading={qualityMutation.isPending} okText="保存状态">
        <Alert type="info" showIcon message="更正当前库存批次的质量状态，不改变数量或库位。只有实际检验合格才可设为已检合格；这里不需要订单或流程卡。" style={{ marginBottom: 16 }} />
        <Form form={qualityForm} layout="vertical">
          <Form.Item label="质量状态" name="quality_status" rules={[{ required: true }]}><Select onChange={(value) => { if (value === 'PASSED' && !qualityForm.getFieldValue('inspected_on')) qualityForm.setFieldValue('inspected_on', dayjs().format('YYYY-MM-DD')) }} options={Object.entries(QUALITY_META).map(([value, meta]) => ({ value, label: meta.label }))} /></Form.Item>
          <Form.Item label="品检员" name="inspector_id" rules={[{ required: selectedQualityStatus === 'PASSED', message: '已检合格必须选择品检员' }]}><Select allowClear showSearch optionFilterProp="label" classNames={INVENTORY_SELECT_CLASS_NAMES} loading={employeesQuery.isLoading} options={(employeesQuery.data || []).filter((employee: QualityEmployee) => employee.is_active !== false).map((employee: QualityEmployee) => ({ value: employee.id, label: `${employee.employee_no} · ${employee.name}` }))} /></Form.Item>
          <Form.Item label="检验日期（可选）" name="inspected_on"><Input type="date" /></Form.Item>
        </Form>
      </Modal>

      <Modal className="inventory-modal" title={`更正库存产品资料${productCorrectionTarget ? ` · ${productCorrectionTarget.container_code}` : ''}`} open={!!productCorrectionTarget} onCancel={() => setProductCorrectionTarget(undefined)} okButtonProps={{ disabled: readOnly }} onOk={() => void submitProductCorrection()} confirmLoading={productCorrectionMutation.isPending} width={680} okText="保存更正">
        <Alert type="warning" showIcon message="漏填或填错可在这里更正。若本次入库选错了产品，请选择另一个已有产品；直接修改字段时，其他使用同一产品资料的库存批次也会同步显示更正。" style={{ marginBottom: 16 }} />
        <Form form={productCorrectionForm} layout="vertical">
          <Form.Item label="更换为已有产品（可选）" name="replacement_product_id"><Select allowClear showSearch optionFilterProp="label" classNames={INVENTORY_SELECT_CLASS_NAMES} onChange={fillProductCorrectionForm} placeholder="仅选错产品时使用" options={products.filter((item) => item.id !== productCorrectionTarget?.product_id).map((item) => ({ value: item.id, label: `${item.product_code || item.product_name || '-'} · ${item.specification || '-'} · ${item.material || '-'}` }))} /></Form.Item>
          <Row gutter={12}><Col xs={24} sm={12}><Form.Item label="产品编号" name="product_code"><Input /></Form.Item></Col><Col xs={24} sm={12}><Form.Item label="产品名称" name="product_name"><Input /></Form.Item></Col></Row>
          <Row gutter={12}><Col xs={24} sm={12}><Form.Item label="规格" name="specification"><Input /></Form.Item></Col><Col xs={24} sm={12}><Form.Item label="材质" name="material"><Input /></Form.Item></Col></Row>
          <Form.Item label="成品单重(g)" name="unit_weight_g" extra="填写后会同步到品检出货的产品单重历史，并成为后续默认值。"><InputNumber min={0.00001} precision={5} style={{ width: '100%' }} /></Form.Item>
          <Form.Item label="更正说明（可选）" name="reason"><Input.TextArea rows={2} placeholder="例如：入库时漏填规格、误选了产品" maxLength={300} showCount /></Form.Item>
        </Form>
      </Modal>

      <Modal className="inventory-modal" title={`库存移库${moveTarget ? ` · ${moveTarget.containerCode}` : ''}`} open={!!moveTarget} onCancel={() => setMoveTarget(undefined)} okButtonProps={{ disabled: readOnly }} onOk={() => void submitMove()} confirmLoading={moveMutation.isPending} okText="确认移库">
        <Alert type="info" showIcon message="移库只改变固定库位，不改变产品、批次、质量状态或库存数量。" style={{ marginBottom: 16 }} />
        <Form form={moveForm} layout="vertical">
          <Form.Item label="目标库位" required><div className="inventory-scan-field"><Form.Item name="location_id" noStyle rules={[{ required: true, message: '请选择目标库位' }]}><Select showSearch optionFilterProp="label" classNames={INVENTORY_SELECT_CLASS_NAMES} options={moveLocationOptions} /></Form.Item><Button aria-label="扫描目标库位" icon={<CameraOutlined />} onClick={() => setScanPurpose('MOVE')}>扫码</Button></div></Form.Item>
          <Form.Item label="移库原因" name="reason"><Input.TextArea rows={2} placeholder="例如：货架整理、腾挪库位" /></Form.Item>
        </Form>
      </Modal>

      <Modal className="inventory-modal" title="登记冰箱胶料余料" open={remainderOpen} onCancel={() => setRemainderOpen(false)} okButtonProps={{ disabled: readOnly }} onOk={() => void submitRemainder()} confirmLoading={remainderMutation.isPending} okText="保存记录">
        <Form form={remainderForm} layout="vertical">
          <Row gutter={12}><Col xs={24} sm={12}><Form.Item label="胶料材质" name="material" rules={[{ required: true, message: '请填写胶料材质' }]}><Input placeholder="例如：PP、ABS" /></Form.Item></Col><Col xs={24} sm={12}><Form.Item label="重量(kg)" name="weight_kg" rules={[{ required: true, type: 'number', min: 0.001, message: '请输入大于0的重量' }]}><InputNumber min={0.001} precision={3} style={{ width: '100%' }} /></Form.Item></Col></Row>
          <Form.Item label="入冰箱时间" name="stored_on"><Input type="datetime-local" /></Form.Item>
          <Form.Item label="备注" name="note"><Input.TextArea rows={2} placeholder="可填写来源订单或颜色等补充信息" /></Form.Item>
        </Form>
      </Modal>

      <Modal className="inventory-modal" title={`登记胶料使用${remainderUseTarget ? ` · ${remainderUseTarget.material}` : ''}`} open={!!remainderUseTarget} onCancel={() => setRemainderUseTarget(undefined)} okButtonProps={{ disabled: readOnly }} onOk={() => void submitRemainderUse()} confirmLoading={remainderUseMutation.isPending} okText="保存使用记录">
        <Alert type="info" showIcon message={`当前剩余 ${remainderUseTarget?.remaining_weight_kg ?? 0} kg`} style={{ marginBottom: 16 }} />
        <Form form={remainderUseForm} layout="vertical">
          <Form.Item label="使用重量(kg)" name="weight_kg" rules={[{ required: true, type: 'number', min: 0.001, message: '请输入大于0的重量' }]}><InputNumber min={0.001} max={Number(remainderUseTarget?.remaining_weight_kg || 0)} precision={3} style={{ width: '100%' }} /></Form.Item>
          <Form.Item label="使用说明" name="note"><Input.TextArea rows={2} /></Form.Item>
        </Form>
      </Modal>

      <QualityQrScanner
        open={!!scanPurpose}
        title={scanPurpose === 'RECEIPT' ? '扫描入库库位' : scanPurpose === 'MOVE' ? '扫描目标库位' : '扫码查询库位'}
        description="手机可直接对准标签二维码；外接扫码枪可扫描条形码，也可以在下方手工输入库位编号。"
        continuous={false}
        formats={INVENTORY_SCAN_FORMATS}
        normalizeValue={normalizeInventoryLocationCode}
        isValidValue={isInventoryLocationCode}
        valueNoun="库位"
        counterUnit="个"
        invalidMessage="未识别为ERP库位编号，请对准完整二维码或条形码。"
        manualPlaceholder="库位编号，如 K01-L01-P01"
        videoLabel="库位标签扫码取景画面"
        onClose={() => setScanPurpose(undefined)}
        onScan={handleLocationScan}
      />
    </div>
  )
}

export function InventoryLocationPage() {
  const { locationCode } = useParams<{ locationCode: string }>()
  const navigate = useNavigate()
  return <InventoryPage initialLocationCode={locationCode} onLocationDetailClose={() => navigate('/inventory', { replace: true })} />
}
import { useBusinessReturn } from '../navigation'
