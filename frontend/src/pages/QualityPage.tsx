import {
  AuditOutlined,
  CheckCircleOutlined,
  EditOutlined,
  EyeOutlined,
  PlusOutlined,
  QrcodeOutlined,
  ReloadOutlined,
  SearchOutlined,
  SendOutlined,
  WarningOutlined,
} from '@ant-design/icons'
import { Alert, App, AutoComplete, Button, Card, Col, DatePicker, Empty, Grid, Input, Pagination, Progress, Row, Select, Skeleton, Space, Statistic, Table, Tabs, Tag, Typography } from 'antd'
import type { TableColumnsType } from 'antd'
import { shiftText } from '../components/dispatchDefaults'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import dayjs, { type Dayjs } from 'dayjs'
import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { orderApi, productionApi, qualityApi, qualityWorkflowApi, toList, updateListRows } from '../api/client'
import {
  QualityEmployeeDrawer,
  QualityReworkDrawer,
  QualityShipmentDrawer,
} from '../components/QualityFormDrawers'
import { useCanManageBusiness, useReadOnly } from '../access'
import { PageTitle } from '../components/PageTitle'
import { QualityShippingWorkflow } from '../components/QualityShippingWorkflow'
import { QualityWorkflowManagement, ShipmentBatchReviewDrawer } from '../components/QualityWorkflowManagement'
import { QualityWeightShipmentDrawer } from '../components/QualityWeightShipmentDrawer'
import { OutboundLedger } from '../components/OutboundLedger'
import { QualitySupplements, getSupplementConfig, supplementLabel, type SupplementStart } from '../components/QualitySupplements'
import {
  QualityReturnReworkAttemptDrawer,
  QualityReturnReworkDrawer,
  QualityReworkCaseDetailDrawer,
} from '../components/QualityReturnReworkDrawer'
import { QualityReworkCaseMobileList } from '../components/QualityReworkCaseMobileList'
import { QualityFlowCardReturnDrawer, QualityProcessCardReplacementDrawer } from '../components/QualityFlowCardReturnDrawer'
import { formatQualityDate, isHighReworkCount, qualityEventValue, qualityNumber, reworkCaseSourceTitle } from '../quality'
import type {
  ApiList,
  QualityDailyTrend,
  QualityEmployee,
  QualityEmployeeRole,
  QualityOrder,
  QualityOrderStatistics,
  QualityReworkAttempt,
  QualityReworkCase,
  QualityShipment,
  QualityShipmentBatch,
  QualityShipmentLedgerRow,
  ReturnRework,
  ReturnReworkStatus,
} from '../types'

const { RangePicker } = DatePicker

const ORDER_STATUS_META = {
  OPEN: { text: '进行中', color: 'processing' },
  COMPLETED: { text: '已完成', color: 'success' },
  CANCELLED: { text: '已取消', color: 'default' },
} as const

const REWORK_STATUS_META: Record<ReturnReworkStatus, { text: string; color: string }> = {
  PENDING: { text: '待处理', color: 'warning' },
  PROCESSING: { text: '处理中', color: 'processing' },
  COMPLETED: { text: '已完成', color: 'success' },
}

const REASON_META: Record<string, string> = {
  APPEARANCE: '外观',
  STICKING: '粘皮',
  DIMENSION: '尺寸',
  MATERIAL: '材质',
  MIXED: '混料 / 混装',
  PACKAGING: '包装',
  OTHER: '其他',
}

const ROLE_META: Record<QualityEmployeeRole, { text: string; color: string }> = {
  PRODUCTION: { text: '前端生产', color: 'green' },
  INSPECTOR: { text: '品检员', color: 'blue' },
  REWORKER: { text: '返工员', color: 'orange' },
  BOTH: { text: '品检兼返工', color: 'purple' },
}

function responseCount(payload: unknown) {
  if (Array.isArray(payload)) return payload.length
  if (!payload || typeof payload !== 'object') return undefined
  const count = (payload as { count?: unknown }).count
  if (count == null || count === '') return undefined
  const parsed = Number(count)
  return Number.isFinite(parsed) ? parsed : undefined
}

function rateText(value: number | string | null | undefined) {
  if (value === null || value === undefined || value === '') return '—'
  const parsed = Number(value)
  return Number.isFinite(parsed) ? `${parsed.toFixed(2)}%` : '-'
}

function reworkCountTag(value: number) {
  return isHighReworkCount(value)
    ? <Tag color="error" icon={<WarningOutlined />}>{value} 次</Tag>
    : <Tag>{value || 0} 次</Tag>
}

export function DailyTrend({ rows, loading }: { rows: QualityDailyTrend[]; loading: boolean }) {
  const activityRows = rows.filter((item) => [
    item.inspection_quantity,
    item.shipped_quantity,
    item.returned_quantity,
    item.reworked_quantity,
  ].some((value) => Number(value || 0) > 0) || Boolean(item.inspection_record_count || item.rework_record_count))
  const maxInspection = Math.max(1, ...activityRows.map((item) => Number(item.inspection_quantity || 0)))
  return (
    <Card className="quality-trend-card" title={<span><AuditOutlined /> 每日质检与出货趋势</span>}>
      {loading ? <Skeleton active paragraph={{ rows: 5 }} /> : activityRows.length ? (
        <div className="quality-trend-list">
          {activityRows.map((item) => (
            <div className="quality-trend-row" key={item.date}>
              <strong>{formatQualityDate(item.date, 'MM-DD')}</strong>
              <div className="quality-trend-main">
                {qualityEventValue(item, 'inspection') != null && <Progress percent={Math.round((Number(item.inspection_quantity || 0) / maxInspection) * 100)} showInfo={false} strokeColor="#2f6f9f" />}
                <div className="quality-trend-values">
                  <span>质检 {qualityEventValue(item, 'inspection') == null ? '未登记' : qualityNumber(item.inspection_quantity)}</span>
                  <span>出货 {qualityNumber(item.shipped_quantity)}</span>
                  <span className={Number(item.returned_quantity) > 0 ? 'quality-danger-text' : ''}>退货 {qualityNumber(item.returned_quantity)}</span>
                  <span>返工 {qualityEventValue(item, 'rework') == null ? '未登记' : qualityNumber(item.reworked_quantity)}</span>
                </div>
              </div>
            </div>
          ))}
        </div>
      ) : <Empty description="所选日期暂无质检、出货或返工记录" />}
    </Card>
  )
}

function shipmentLedgerValues(values?: Array<string | null | undefined>) {
  return [...new Set((values || []).map((value) => String(value || '').trim()).filter(Boolean))]
}

function ShipmentLedgerMobileList({
  rows,
  loading,
  onOpen,
  emptyText,
}: {
  rows: QualityShipmentLedgerRow[]
  loading: boolean
  onOpen: (row: QualityShipmentLedgerRow) => void
  emptyText: string
}) {
  if (loading) return <Skeleton active paragraph={{ rows: 5 }} />
  if (!rows.length) return <Empty description={emptyText} />
  return <div className="quality-shipment-ledger-mobile-list">
    {rows.map((row) => {
      const orderNos = shipmentLedgerValues(row.order_nos)
      const itemNos = shipmentLedgerValues(row.item_nos)
      const products = shipmentLedgerValues(row.product_names)
      const specs = shipmentLedgerValues(row.specifications)
      const materials = shipmentLedgerValues(row.materials)
      const inspectors = shipmentLedgerValues((row.inspectors || []).map((item) => item.name))
      return <Card key={row.key} size="small" className="quality-shipment-ledger-mobile-card">
        <div className="quality-shipment-ledger-mobile-heading">
          <div><Button type="link" className="table-primary-link" onClick={() => onOpen(row)}><strong>{row.shipment_no}</strong></Button><Typography.Text type="secondary">{row.shipment_date ? formatQualityDate(row.shipment_date) : '待补日期'}</Typography.Text></div>
          <Tag color={row.supplement_kind ? 'purple' : row.source_type === 'WEIGHTED' ? 'blue' : 'default'}>{row.supplement_kind ? supplementLabel(row.supplement_kind) : row.source_type === 'WEIGHTED' ? '重量出货' : '件数出货'}</Tag>
          {row.reused_card_no && <Tag>沿用原卡 {row.reused_card_no}</Tag>}
        </div>
        <div className="quality-shipment-ledger-mobile-grid">
          <span><small>订单 / 项次</small><b>{orderNos.join('、') || '-'}{itemNos.length ? ` / ${itemNos.join('、')}` : ''}</b></span>
          <span><small>产品</small><b>{products.join('、') || '-'}</b></span>
          <span><small>规格 / 材质</small><b>{[specs.join('、'), materials.join('、')].filter(Boolean).join(' · ') || '-'}</b></span>
          <span><small>品检员</small><b>{inspectors.join('、') || '待补录'}</b></span>
          <span><small>实际出货</small><b>{row.supplement_kind && row.shipped_quantity == null ? '件数待核' : qualityNumber(row.shipped_quantity) + ' 件'} · {row.net_weight_kg == null ? '-' : `${qualityNumber(row.net_weight_kg, 3)} kg`}</b></span>
          <span><small>退货 / 返工</small><b className={Number(row.returned_quantity || 0) > 0 ? 'quality-danger-text' : ''}>{row.supplement_kind && row.returned_quantity == null ? '件数待核' : qualityNumber(row.returned_quantity)} / {row.supplement_kind && row.rework_count == null ? '未登记' : qualityNumber(row.rework_count) + ' 次'}</b></span>
        </div>
        <Button block icon={<EyeOutlined />} onClick={() => onOpen(row)}>{row.supplement_kind ? '查看补货明细' : '查看明细 / 修改品检员'}</Button>
      </Card>
    })}
  </div>
}

type OrderRow = { order: QualityOrder; stats?: QualityOrderStatistics }

export function QualityPage() {
  const readOnly = useReadOnly()
  const canManageBusiness = useCanManageBusiness()
  const sourceReturn = useBusinessReturn(new URLSearchParams(window.location.search).get('return_to'), '')
  const [moreFilters, setMoreFilters] = useState(false)
  const [expandedLedger, setExpandedLedger] = useState(false)
  const navigate = useNavigate()
  const screens = Grid.useBreakpoint()
  const mobile = screens.md === false
  const queryClient = useQueryClient()
  const { message } = App.useApp()
  const [range, setRange] = useState<[Dayjs, Dayjs]>(() => {
    const params = new URLSearchParams(window.location.search)
    const from = dayjs(params.get('date_from'))
    const to = dayjs(params.get('date_to'))
    return params.has('date_from') && params.has('date_to') && from.isValid() && to.isValid() ? [from, to] : [dayjs().startOf('month'), dayjs()]
  })
  const [dueRange, setDueRange] = useState<[Dayjs, Dayjs] | null>(null)
  const [query, setQuery] = useState(new URLSearchParams(window.location.search).get('q') || '')
  const [shipmentStatus, setShipmentStatus] = useState('CONFIRMED')
  const [orderStatus, setOrderStatus] = useState('')
  const [deliveryStatus, setDeliveryStatus] = useState('')
  const [specificationFilter, setSpecificationFilter] = useState('')
  const [materialFilter, setMaterialFilter] = useState('')
  const [debouncedQuery, setDebouncedQuery] = useState('')
  const [debouncedSpecificationFilter, setDebouncedSpecificationFilter] = useState('')
  const [debouncedMaterialFilter, setDebouncedMaterialFilter] = useState('')
  const [inspectorFilter, setInspectorFilter] = useState<number>()
  const [ordering, setOrdering] = useState('-shipment_date')
  const [supplementKindFilter, setSupplementKindFilter] = useState<'REQUEST' | 'REPLACEMENT' | 'RESHIP'>()
  const [ledgerPage, setLedgerPage] = useState(1)
  const [ledgerPageSize, setLedgerPageSize] = useState(20)
  const [activeTab, setActiveTab] = useState(() => ['workflow', 'daily', 'reworks', 'orders', 'employees'].includes(new URLSearchParams(window.location.search).get('tab') || '') ? new URLSearchParams(window.location.search).get('tab')! : 'workflow')
  const [shipmentForm, setShipmentForm] = useState<{ shipment?: QualityShipment; mode?: 'PIECES' | 'WEIGHTED' }>()
  const [pieceReturnForm, setPieceReturnForm] = useState<{ rework?: ReturnRework }>()
  const [shipmentSessionKey, setShipmentSessionKey] = useState(0)
  const [batchReviewItem, setBatchReviewItem] = useState<QualityShipmentBatch>()
  const [linkedBatchId, setLinkedBatchId] = useState(() => Number(new URLSearchParams(window.location.search).get('shipment_batch_id')) || undefined)
  const linkedBatchQuery = useQuery({
    queryKey: ['quality', 'shipment-batch-detail', linkedBatchId],
    queryFn: () => qualityWorkflowApi.getShipmentBatch(linkedBatchId!),
    enabled: Boolean(linkedBatchId),
  })
  const [batchAmendItem, setBatchAmendItem] = useState<QualityShipmentBatch>()
  const [returnReworkOpen, setReturnReworkOpen] = useState(false)
  const [flowCardReturnOpen, setFlowCardReturnOpen] = useState(false)
  const [flowCardReturnSessionKey, setFlowCardReturnSessionKey] = useState(0)
  const [replacementOpen, setReplacementOpen] = useState(false)
  const [returnReworkDetail, setReturnReworkDetail] = useState<QualityReworkCase>()
  const [returnReworkAttempt, setReturnReworkAttempt] = useState<QualityReworkCase>()
  const [resumeReturnAfterShipment, setResumeReturnAfterShipment] = useState(false)
  const [employeeForm, setEmployeeForm] = useState<{ employee?: QualityEmployee }>()
  const [supplementStart, setSupplementStart] = useState<SupplementStart | undefined>(() => {
    const params = new URLSearchParams(window.location.search)
    const id = Number(params.get('supplement_batch_id'))
    const issueId = Number(params.get('supplement_issue_id'))
    return id > 0 ? { batchId: id } : issueId > 0 ? { issueId } : undefined
  })
  const supplementConfigQuery = useQuery({
    queryKey: ['quality', 'supplement-config'],
    queryFn: getSupplementConfig,
    staleTime: 60_000,
  })
  const [reworkQuickFilter, setReworkQuickFilter] = useState('ALL')
  const [reworkPage, setReworkPage] = useState(1)
  const [linkedReworkId, setLinkedReworkId] = useState(() => Number(new URLSearchParams(window.location.search).get('rework_case_id')) || undefined)
  const linkedReworkQuery = useQuery({ queryKey: ['quality', 'rework-case-detail', linkedReworkId], queryFn: ({ signal }) => qualityWorkflowApi.getReworkCase(linkedReworkId!, { signal }), enabled: Boolean(linkedReworkId), retry: false })
  const [reworkMoreOpen, setReworkMoreOpen] = useState(false)
  const [reworkRange, setReworkRange] = useState<[Dayjs, Dayjs] | null>(null)
  const [reworkReasonFilter, setReworkReasonFilter] = useState('')
  const [reworkCustomerFilter, setReworkCustomerFilter] = useState('')
  const dateFrom = range[0].format('YYYY-MM-DD')
  const dateTo = range[1].format('YYYY-MM-DD')
  const searchUpdating = query.trim() !== debouncedQuery || specificationFilter.trim() !== debouncedSpecificationFilter || materialFilter.trim() !== debouncedMaterialFilter
  const dueDateFrom = dueRange?.[0].format('YYYY-MM-DD')
  const dueDateTo = dueRange?.[1].format('YYYY-MM-DD')
  const workflowTab = activeTab === 'workflow'
  const dailyTab = activeTab === 'daily'
  const reworksTab = activeTab === 'reworks'
  const ordersTab = activeTab === 'orders'
  // A scan session needs authoritative per-card requests, not repeated full
  // history refreshes between packages. Dirty ledgers refetch once on closing.
  const scanWorkOpen = flowCardReturnOpen || Boolean(
    shipmentForm && shipmentForm.mode !== 'PIECES' && !shipmentForm.shipment,
  )
  const orderDataEnabled = workflowTab || dailyTab || ordersTab || Boolean(shipmentForm)

  useEffect(() => {
    if (!scanWorkOpen) return
    const historyKeys = new Set(['summary', 'shipments', 'shipment-ledger', 'process-cards', 'unit-weights', 'shipment-batches', 'rework-cases', 'reworks'])
    // Abort GET downloads as well as pausing refetch: otherwise the browser's
    // connection slots can still be occupied by an already-open history page.
    void queryClient.cancelQueries({ predicate: ({ queryKey }) =>
      (queryKey[0] === 'quality' && historyKeys.has(String(queryKey[1])))
      || (queryKey[0] === 'orders' && queryKey[1] === 'quality-options'),
    })
  }, [queryClient, scanWorkOpen])

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(query.trim())
      setDebouncedSpecificationFilter(specificationFilter.trim())
      setDebouncedMaterialFilter(materialFilter.trim())
      setLedgerPage(1)
      setReworkPage(1)
    }, 350)
    return () => window.clearTimeout(timer)
  }, [query, specificationFilter, materialFilter, dateFrom, dateTo, dueDateFrom, dueDateTo, shipmentStatus, orderStatus, deliveryStatus, inspectorFilter, ordering, reworkQuickFilter, reworkRange, reworkReasonFilter, reworkCustomerFilter])

  const openShipmentForm = (shipment?: QualityShipment, mode?: 'PIECES' | 'WEIGHTED') => {
    setShipmentSessionKey((value) => value + 1)
    setShipmentForm({ shipment, mode })
  }

  const openFlowCardReturn = () => {
    if (readOnly) return
    setFlowCardReturnSessionKey((value) => value + 1)
    setFlowCardReturnOpen(true)
  }

  const summaryQuery = useQuery({
    queryKey: ['quality', 'summary', dateFrom, dateTo],
    queryFn: ({ signal }) => qualityApi.summary({ date_from: dateFrom, date_to: dateTo }, { signal }),
    enabled: activeTab !== 'employees' && !scanWorkOpen,
  })
  const employeesQuery = useQuery({
    queryKey: ['quality', 'employees'],
    queryFn: async () => toList(await qualityApi.listEmployees({ page_size: 1000 })),
  })
  const pendingIdentityQuery = useQuery({
    queryKey: ['production', 'employee-identity-matches', 'PENDING'],
    queryFn: () => productionApi.listEmployeeIdentityMatches({ status: 'PENDING' }),
    enabled: activeTab === 'employees',
  })
  const resolveIdentityMutation = useMutation({
    mutationFn: ({ matchId, employeeId }: { matchId: number; employeeId?: number | null }) => productionApi.resolveEmployeeIdentityMatch(matchId, employeeId),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['production', 'employee-identity-matches'] }),
        queryClient.invalidateQueries({ queryKey: ['production', 'employees'] }),
        queryClient.invalidateQueries({ queryKey: ['quality', 'employees'] }),
        queryClient.invalidateQueries({ queryKey: ['analytics'] }),
      ])
      message.success('历史员工身份已确认，生产记录已统一归档')
    },
    onError: (error: Error) => message.error(error.message),
  })
  const ordersQuery = useQuery({
    queryKey: ['orders', 'quality-options'],
    queryFn: async ({ signal }) => toList(await orderApi.list({ page_size: 200 }, { signal })),
    enabled: orderDataEnabled && !scanWorkOpen,
  })
  const shipmentLedgerQuery = useQuery({
    queryKey: ['quality', 'shipment-ledger', { dateFrom, dateTo, dueDateFrom, dueDateTo, debouncedQuery, shipmentStatus, orderStatus, deliveryStatus, debouncedSpecificationFilter, debouncedMaterialFilter, inspectorFilter, ordering, ledgerPage, ledgerPageSize, workflowTab, supplementKindFilter }],
    queryFn: async ({ signal }) => qualityApi.listShipmentLedger({
      source_type: workflowTab ? 'WEIGHTED' : undefined,
      supplement_kind: dailyTab ? supplementKindFilter : undefined,
      q: debouncedQuery,
      shipment_status: shipmentStatus,
      order_status: orderStatus || undefined,
      delivery_status: deliveryStatus || undefined,
      specification: debouncedSpecificationFilter || undefined,
      material: debouncedMaterialFilter || undefined,
      inspector: inspectorFilter,
      date_from: dateFrom,
      date_to: dateTo,
      due_date_from: dueDateFrom,
      due_date_to: dueDateTo,
      ordering,
      compact: true,
      page: ledgerPage,
      page_size: ledgerPageSize,
    }, { signal }),
    enabled: (workflowTab || dailyTab) && !scanWorkOpen,
  })
  const shipmentOptionsQuery = useQuery({
    queryKey: ['quality', 'shipments', 'options'],
    queryFn: async ({ signal }) => toList(await qualityApi.listShipments({ page_size: 200 }, { signal })),
    enabled: (workflowTab || dailyTab || reworksTab) && !scanWorkOpen,
  })
  const reworksQuery = useQuery({
    queryKey: ['quality', 'reworks', { dateFrom, dateTo, debouncedQuery }],
    queryFn: async ({ signal }) => toList(await qualityApi.listReworks({ q: debouncedQuery, date_from: dateFrom, date_to: dateTo, page_size: 200 }, { signal })),
    enabled: reworksTab && !scanWorkOpen,
  })
  const processCardsQuery = useQuery({
    queryKey: ['quality', 'process-cards', { debouncedQuery, debouncedSpecificationFilter, debouncedMaterialFilter }],
    queryFn: async ({ signal }) => qualityWorkflowApi.listProcessCards({ q: debouncedQuery, specification: debouncedSpecificationFilter || undefined, material: debouncedMaterialFilter || undefined, page_size: 200 }, { signal }),
    retry: false,
    enabled: (workflowTab || Boolean(replacementOpen)) && !scanWorkOpen,
  })
  const unitWeightsQuery = useQuery({
    queryKey: ['quality', 'unit-weights', debouncedQuery],
    queryFn: async ({ signal }) => qualityWorkflowApi.listUnitWeights({ q: debouncedQuery, page_size: 200 }, { signal }),
    retry: false,
    enabled: workflowTab && !scanWorkOpen,
  })
  const batchesQuery = useQuery({
    queryKey: ['quality', 'shipment-batches', { dateFrom, dateTo, dueDateFrom, dueDateTo, debouncedQuery, shipmentStatus, orderStatus, deliveryStatus, debouncedSpecificationFilter, debouncedMaterialFilter, inspectorFilter, ordering }],
    queryFn: async ({ signal }) => qualityWorkflowApi.listShipmentBatches({
      q: debouncedQuery,
      status: shipmentStatus,
      order_status: orderStatus || undefined,
      delivery_status: deliveryStatus || undefined,
      specification: debouncedSpecificationFilter || undefined,
      material: debouncedMaterialFilter || undefined,
      inspector: inspectorFilter,
      date_from: dateFrom,
      date_to: dateTo,
      due_date_from: dueDateFrom,
      due_date_to: dueDateTo,
      ordering,
      page_size: 200,
    }, { signal }),
    retry: false,
    enabled: workflowTab && !scanWorkOpen,
  })
  const shipmentBatchOptionsQuery = useQuery({
    queryKey: ['quality', 'shipment-batches', 'confirmed-options'],
    queryFn: async ({ signal }) => toList(await qualityWorkflowApi.listShipmentBatches({ status: 'CONFIRMED', ordering: '-shipment_date', page_size: 200 }, { signal })),
    retry: false,
    // A new shipment only needs the server-side duplicate check. Loading the
    // full confirmed-batch history here can be megabytes of nested line data
    // and competes with the first process-card scan on SQLite. Keep this
    // option list for workflows that actually select a historical batch.
    enabled: (reworksTab || returnReworkOpen) && !scanWorkOpen,
  })
  const reworkCasesQuery = useQuery({
    queryKey: ['quality', 'rework-cases', { debouncedQuery, reworkPage, reworkQuickFilter, reworkRange, reworkReasonFilter, reworkCustomerFilter }],
    queryFn: async ({ signal }) => qualityWorkflowApi.listReworkCases({ q: debouncedQuery, page: reworkPage, page_size: 50, quick_filter: reworkQuickFilter, date_from: reworkRange?.[0].format('YYYY-MM-DD'), date_to: reworkRange?.[1].format('YYYY-MM-DD'), reason_text: reworkReasonFilter || undefined, customer: reworkCustomerFilter || undefined }, { signal }),
    retry: false,
    enabled: (workflowTab || reworksTab) && !scanWorkOpen,
  })

  const employees = useMemo(() => employeesQuery.data || [], [employeesQuery.data])
  const orders = useMemo(() => ordersQuery.data || [], [ordersQuery.data])
  const shipmentLedger = useMemo(() => shipmentLedgerQuery.data ? toList(shipmentLedgerQuery.data) : [], [shipmentLedgerQuery.data])
  const ledgerTotal = Array.isArray(shipmentLedgerQuery.data) ? shipmentLedgerQuery.data.length : shipmentLedgerQuery.data?.count || 0
  const shipmentOptions = shipmentOptionsQuery.data || []
  const reworks = reworksQuery.data || []
  const processCards = useMemo(() => processCardsQuery.data ? toList(processCardsQuery.data) : [], [processCardsQuery.data])
  const unitWeights = useMemo(() => unitWeightsQuery.data ? toList(unitWeightsQuery.data) : [], [unitWeightsQuery.data])
  const shipmentBatches = useMemo(() => batchesQuery.data ? toList(batchesQuery.data) : [], [batchesQuery.data])
  const workflowShipmentLedger = useMemo(
    () => shipmentLedger.filter((row) => row.source_type === 'WEIGHTED'),
    [shipmentLedger],
  )
  const shipmentBatchOptions = shipmentBatchOptionsQuery.data || []
  const reworkCases = useMemo(() => reworkCasesQuery.data ? toList(reworkCasesQuery.data) : [], [reworkCasesQuery.data])
  const processCardsTotal = responseCount(processCardsQuery.data)
  const unitWeightsTotal = responseCount(unitWeightsQuery.data)
  const shipmentBatchesTotal = responseCount(batchesQuery.data)
  const reworkCasesTotal = responseCount(reworkCasesQuery.data)
  const summary = summaryQuery.data
  const totals = summary?.totals
  const shipmentAttribution = summary?.shipment_attribution
  const specificationOptions = useMemo(() => [...new Set([
    ...orders.map((order) => order.specification),
    ...processCards.map((card) => card.specification_snapshot),
    ...shipmentLedger.flatMap((row) => row.specifications || []),
  ].map((value) => String(value || '').trim()).filter(Boolean))].sort(), [orders, processCards, shipmentLedger])
  const materialOptions = useMemo(() => [...new Set([
    ...orders.map((order) => order.material),
    ...processCards.map((card) => card.material_snapshot),
    ...shipmentLedger.flatMap((row) => row.materials || []),
  ].map((value) => String(value || '').trim()).filter(Boolean))].sort(), [orders, processCards, shipmentLedger])
  const keyword = query.trim().toLowerCase()
  const filteredReworkCases = reworkCases

  const refreshAfterShipment = async () => {
    if (scanWorkOpen) {
      await Promise.all(['quality', 'orders', 'analytics', 'dashboard', 'product-specifications'].map((key) =>
        queryClient.invalidateQueries({ queryKey: [key], refetchType: 'none' }),
      ))
      return
    }
    const tasks: Array<Promise<unknown>> = []
    if (orderDataEnabled) tasks.push(ordersQuery.refetch())
    if (dailyTab) tasks.push(shipmentLedgerQuery.refetch(), summaryQuery.refetch())
    if (workflowTab || dailyTab || reworksTab || shipmentForm) tasks.push(shipmentOptionsQuery.refetch())
    if (workflowTab || replacementOpen) tasks.push(processCardsQuery.refetch())
    if (workflowTab) tasks.push(unitWeightsQuery.refetch(), batchesQuery.refetch())
    if (reworksTab || returnReworkOpen) tasks.push(shipmentBatchOptionsQuery.refetch())
    if (workflowTab || reworksTab) tasks.push(reworkCasesQuery.refetch())
    if (reworksTab) tasks.push(reworksQuery.refetch())
    await Promise.all([
      ...tasks,
      queryClient.invalidateQueries({ queryKey: ['quality', 'shipment-batch-detail'] }),
      queryClient.invalidateQueries({ queryKey: ['quality', 'returnable-batches'] }),
      queryClient.invalidateQueries({ queryKey: ['analytics'] }),
      queryClient.invalidateQueries({ queryKey: ['dashboard'] }),
      queryClient.invalidateQueries({ queryKey: ['orders'] }),
      queryClient.invalidateQueries({ queryKey: ['quality', 'return-allocation-preview'] }),
      queryClient.invalidateQueries({ queryKey: ['product-specifications'] }),
    ])
  }

  const refreshAfterShipmentInBackground = () => {
    void refreshAfterShipment().catch(() => {
      message.warning('业务数据已经保存，但部分看板刷新失败，请稍后手动刷新。')
    })
  }

  const upsertReworkCaseCache = (saved: QualityReworkCase | QualityReworkCase[]) => {
    const incoming = Array.isArray(saved) ? saved : [saved]
    if (!incoming.length) return
    queryClient.setQueryData<ApiList<QualityReworkCase> | QualityReworkCase[]>(['quality', 'rework-cases'], (current = []) => updateListRows(current, (rows) => {
      const merged = new Map(rows.map((item) => [String(item.id), item]))
      incoming.forEach((item) => merged.set(String(item.id), { ...merged.get(String(item.id)), ...item }))
      return [...merged.values()].sort((left, right) =>
        String(right.opened_on || '').localeCompare(String(left.opened_on || ''))
        || String(right.id).localeCompare(String(left.id), undefined, { numeric: true }),
      )
    }))
  }

  const markRelatedCachesStale = (keys: string[][]) => {
    keys.forEach((queryKey) => {
      // Mounted consumers refetch immediately; do not wait for the analytics
      // 60-second timer. Inactive pages remain stale and refetch on opening.
      void queryClient.invalidateQueries({ queryKey, refetchType: scanWorkOpen ? 'none' : 'active' }).catch(() => {
        message.warning('记录已保存，关联页面读取失败，请重试刷新。')
      })
    })
  }

  const refreshReturnDataInBackground = (tasks: Array<() => Promise<unknown>>) => {
    if (scanWorkOpen) {
      void queryClient.invalidateQueries({ queryKey: ['quality'], refetchType: 'none' })
      return
    }
    void Promise.allSettled(tasks.map((task) => task()))
  }

  const refreshAfterReturn = (saved: QualityReworkCase | QualityReworkCase[]) => {
    upsertReworkCaseCache(saved)
    markRelatedCachesStale([
      ['quality', 'returnable-batches'],
      ['analytics'],
      ['dashboard'],
      ['orders'],
      ['quality', 'return-allocation-preview'],
    ])
    refreshReturnDataInBackground([
      () => reworkCasesQuery.refetch(),
      () => processCardsQuery.refetch(),
      () => shipmentLedgerQuery.refetch(),
      () => summaryQuery.refetch(),
      () => ordersQuery.refetch(),
    ])
  }

  const refreshAfterReworkAttempt = (saved: QualityReworkAttempt, caseId: number | string) => {
    queryClient.setQueryData<ApiList<QualityReworkCase> | QualityReworkCase[]>(['quality', 'rework-cases'], (current = []) => updateListRows(current, (rows) => rows.map((item) => {
      if (String(item.id) !== String(caseId)) return item
      const attempts = [...(item.attempts || []).filter((attempt) => String(attempt.id) !== String(saved.id)), saved]
        .sort((left, right) => Number(left.attempt_no || 0) - Number(right.attempt_no || 0))
      const status = saved.status === 'COMPLETED'
        ? 'COMPLETED'
        : saved.status === 'SCRAPPED'
          ? 'SCRAPPED'
          : saved.status === 'WAITING_REINSPECTION'
            ? 'WAITING_REINSPECTION'
            : 'PROCESSING'
      return {
        ...item,
        attempts,
        attempt_count: Math.max(Number(item.attempt_count || 0), attempts.length, Number(saved.attempt_no || 0)),
        status,
      }
    })))
    markRelatedCachesStale([['analytics'], ['dashboard'], ['orders']])
    refreshReturnDataInBackground([
      () => reworkCasesQuery.refetch(),
      () => shipmentLedgerQuery.refetch(),
      () => summaryQuery.refetch(),
    ])
  }

  const refreshAfterReturnChange = (saved: QualityReworkCase) => {
    upsertReworkCaseCache(saved)
    markRelatedCachesStale([
      ['quality', 'returnable-batches'],
      ['analytics'],
      ['dashboard'],
      ['orders'],
      ['quality', 'return-allocation-preview'],
    ])
    refreshReturnDataInBackground([
      () => reworkCasesQuery.refetch(),
      () => processCardsQuery.refetch(),
      () => shipmentLedgerQuery.refetch(),
      () => summaryQuery.refetch(),
      () => ordersQuery.refetch(),
    ])
  }

  const refreshAfterCardReplacement = () => {
    markRelatedCachesStale([['quality', 'process-card-timeline']])
    refreshReturnDataInBackground([
      () => processCardsQuery.refetch(),
      () => reworkCasesQuery.refetch(),
    ])
  }

  const filteredEmployees = useMemo(() => employees.filter((item) => !keyword || [item.employee_no, item.name, item.team, item.role_display].some((value) => String(value || '').toLowerCase().includes(keyword))), [employees, keyword])
  const orderRows = useMemo<OrderRow[]>(() => {
    const stats = new Map((summary?.order_stats || []).map((item) => [item.order_id, item]))
    return orders
      .filter((item) => !keyword || [item.order_no, item.batch_no, item.product_code, item.product_name, item.specification, item.material].some((value) => value.toLowerCase().includes(keyword)))
      .map((order) => ({ order, stats: stats.get(order.id) }))
  }, [keyword, orders, summary?.order_stats])

  const ledgerValues = (values?: Array<string | null | undefined>) => [...new Set((values || []).map((value) => String(value || '').trim()).filter(Boolean))]
  const openLedgerDetail = (row: QualityShipmentLedgerRow) => {
    if (row.supplement_kind) {
      setSupplementStart({ batchId: Number(row.source_id) })
      return
    }
    if (row.source_type === 'WEIGHTED') {
      setLinkedBatchId(Number(row.source_id))
      return
    }
    if (row.shipment) openShipmentForm(row.shipment)
  }
  const ledgerColumns: TableColumnsType<QualityShipmentLedgerRow> = [
    { title: '出货日期', dataIndex: 'shipment_date', fixed: 'left', width: 110, render: (value) => value ? formatQualityDate(value) : <Tag color="warning">待补日期</Tag> },
    { title: '出货单号', dataIndex: 'shipment_no', fixed: 'left', width: 190, render: (value, row) => <span><Button type="link" className="table-primary-link" onClick={() => openLedgerDetail(row)}>{value}</Button><br /><Tag color={row.source_type === 'WEIGHTED' ? 'blue' : 'default'}>{row.supplement_kind ? supplementLabel(row.supplement_kind) : row.source_type === 'WEIGHTED' ? '重量出货' : '件数出货'}</Tag>{row.reused_card_no && <div>沿用原卡 {row.reused_card_no}</div>}</span> },
    { title: '订单 / 项次', key: 'orders', width: 200, render: (_, row) => {
      const orders = ledgerValues(row.order_nos)
      const items = ledgerValues(row.item_nos)
      return <span><strong>{orders.join('、') || '-'}</strong><br /><Typography.Text type="secondary">{items.length ? `项次 ${items.join('、')}` : '-'}</Typography.Text></span>
    } },
    { title: '产品 / 规格 / 材质', key: 'product', width: 240, render: (_, row) => {
      const products = ledgerValues(row.product_names)
      const specifications = ledgerValues(row.specifications)
      const materials = ledgerValues(row.materials)
      return <span><strong>{products.join('、') || '-'}</strong><br /><Typography.Text type="secondary">{[specifications.join('、'), materials.join('、')].filter(Boolean).join(' · ') || '-'}</Typography.Text></span>
    } },
    { title: '交期', dataIndex: 'due_dates', width: 125, render: (values) => ledgerValues(values).map((value) => formatQualityDate(value)).join('、') || '-' },
    { title: '责任品检员', key: 'inspectors', width: 145, render: (_, row) => {
      const names = ledgerValues((row.inspectors || []).map((item) => item.name))
      return names.length ? names.join('、') : <Tag color="warning">待补录</Tag>
    } },
    { title: '质检 / 合格 / 不良', key: 'quality', width: 165, render: (_, row) => row.inspection_quantity == null
      ? '-'
      : <span>{qualityNumber(row.inspection_quantity)} / <span className="quality-good-text">{qualityNumber(row.qualified_quantity)}</span> / <span className={row.defective_quantity ? 'quality-danger-text' : ''}>{qualityNumber(row.defective_quantity)}</span></span> },
    { title: '实际出货', dataIndex: 'shipped_quantity', width: 110, render: (value, row) => <strong>{row.supplement_kind && value == null ? '件数待核' : qualityNumber(value)}</strong> },
    { title: '累计净重', dataIndex: 'net_weight_kg', width: 115, render: (value) => value == null ? '-' : `${qualityNumber(value, 3)} kg` },
    { title: '累计退货', dataIndex: 'returned_quantity', width: 105, render: (value) => value == null ? '-' : <span className={value ? 'quality-danger-text' : ''}>{qualityNumber(value)}</span> },
    { title: '返工次数', dataIndex: 'rework_count', width: 105, render: (value) => value == null ? '-' : reworkCountTag(value) },
    { title: '状态', dataIndex: 'status', width: 100, render: (value) => <Tag color={value === 'CONFIRMED' ? 'success' : value === 'VOID' ? 'default' : 'warning'}>{value === 'CONFIRMED' ? '已确认' : value === 'VOID' ? '已作废' : '草稿'}</Tag> },
    { title: '操作', key: 'action', fixed: 'right', width: 100, render: (_, row) => <Button type="link" icon={<EyeOutlined />} onClick={() => openLedgerDetail(row)}>查看明细</Button> },
  ]

  const reworkColumns: TableColumnsType<ReturnRework> = [
    { title: '日期', dataIndex: 'rework_date', fixed: 'left', width: 110, render: (value) => formatQualityDate(value) },
    { title: '出货单 / 订单', key: 'shipment', fixed: 'left', width: 190, render: (_, record) => <span><strong>{record.shipment?.shipment_no || '-'}</strong><br /><Typography.Text type="secondary">{record.shipment?.order?.order_no || '-'}</Typography.Text></span> },
    { title: '原因', key: 'reason', width: 210, render: (_, record) => <span><Tag>{record.reason_category_display || REASON_META[record.reason_category] || record.reason_category}</Tag><br />{record.reason || '-'}</span> },
    { title: '责任品检员', key: 'responsible', width: 135, render: (_, record) => <Tag color="red">{record.responsible_inspector?.name || '-'}</Tag> },
    { title: '返工处理人', key: 'worker', width: 135, render: (_, record) => <Tag color="orange">{record.rework_employee?.name || '-'}</Tag> },
    { title: '退货 / 返工', key: 'quantities', width: 120, render: (_, record) => `${qualityNumber(record.returned_quantity)} / ${qualityNumber(record.reworked_quantity)}` },
    { title: '返工合格 / 报废', key: 'result', width: 145, render: (_, record) => <span><span className="quality-good-text">{qualityNumber(record.recovered_quantity)}</span> / <span className={record.scrap_quantity ? 'quality-danger-text' : ''}>{qualityNumber(record.scrap_quantity)}</span></span> },
    { title: '返工工时', dataIndex: 'work_hours', width: 105, render: (value) => `${qualityNumber(value, 2)} h` },
    { title: '状态', dataIndex: 'status', width: 100, render: (value: ReturnReworkStatus) => <Tag color={REWORK_STATUS_META[value].color}>{REWORK_STATUS_META[value].text}</Tag> },
    { title: '操作', key: 'action', fixed: 'right', width: 110, render: (_, record) => <Button disabled={readOnly} type="link" onClick={() => setPieceReturnForm({ rework: record })}>修改退货</Button> },
  ]

  const reworkCaseColumns: TableColumnsType<QualityReworkCase> = [
    { title: '退货返工记录', dataIndex: 'case_no', fixed: 'left', width: 180, render: (value, row) => <span><Tag color="orange">{row.return_label || `第 ${row.return_round || row.attempt_count || 1} 次退货返工`}</Tag><br /><Button type="link" className="table-primary-link" onClick={() => setReturnReworkDetail(row)}><strong>{value}</strong></Button><br /><Typography.Text type="secondary">{formatQualityDate(row.opened_on)}</Typography.Text></span> },
    { title: '流程卡', key: 'processCard', width: 190, render: (_, row) => <strong>{row.active_process_card_no || row.process_card_no || row.process_card?.card_no || row.source?.lines?.find((line) => line.card_no)?.card_no || '待绑定流程卡'}</strong> },
    { title: '原出货 / 订单', key: 'source', width: 230, render: (_, row) => <span><strong>{reworkCaseSourceTitle(row)}</strong><br /><Typography.Text type="secondary">{row.source ? `物理批号 ${row.source.shipment_unit_no} · 本组共${row.source.total_batches}批` : '历史来源摘要不完整'}</Typography.Text></span> },
    { title: '产品 / 规格 / 材质', key: 'product', width: 245, render: (_, row) => <span><strong>{row.source?.product_name || '-'}</strong><br /><Typography.Text type="secondary">{[row.source?.specification, row.source?.material].filter(Boolean).join(' · ') || '-'}</Typography.Text></span> },
    { title: '退回整批', key: 'wholeBatch', width: 150, render: (_, row) => row.source ? <span>{qualityNumber(row.source.pieces_per_batch)} 件<br /><Typography.Text type="secondary">{qualityNumber(row.source.single_batch_net_weight_kg, 3)} kg</Typography.Text></span> : `${qualityNumber(row.affected_quantity)} 件` },
    { title: '客户退回 / 实际作业', key: 'attempts', width: 170, render: (_, row) => <span>{row.origin === 'CUSTOMER_RETURN' ? `第 ${row.return_round || '未登记'} 次退回` : '内部返工'}<br />{row.attempt_count || row.attempts?.length ? `已登记 ${row.attempt_count || row.attempts?.length} 次作业` : '实际作业未登记'}</span> },
    { title: '状态', dataIndex: 'status', width: 120, render: (value) => <Tag color={value === 'RESHIPPED' || value === 'COMPLETED' ? 'success' : value === 'SCRAPPED' || value === 'CANCELLED' ? 'default' : 'warning'}>{value === 'WAITING_REWORK' || value === 'OPEN' || value === 'PROCESSING' ? '待返工' : value === 'RESHIPPED' || value === 'COMPLETED' ? '已重新出货' : value === 'WAITING_REINSPECTION' ? '待复检' : value === 'SCRAPPED' ? '已报废' : '已取消'}</Tag> },
    { title: '操作', key: 'action', fixed: 'right', width: 180, render: (_, row) => <Space size={2}><Button type="link" onClick={() => setReturnReworkDetail(row)}>查看</Button>{row.origin === 'CUSTOMER_RETURN' && !['CANCELLED', 'SCRAPPED'].includes(row.status) && <Button disabled={readOnly} type="link" onClick={() => setReturnReworkAttempt(row)}>登记下一轮</Button>}</Space> },
  ]

  const orderColumns: TableColumnsType<OrderRow> = [
    { title: '订单 / 项次 / 批次', key: 'order', fixed: 'left', width: 190, render: (_, row) => <span><strong>{row.order.order_no} / {row.order.item_no || '未记录'}</strong><br /><Typography.Text type="secondary">{row.order.batch_no}</Typography.Text></span> },
    { title: '产品 / 规格', key: 'product', width: 200, render: (_, row) => <span>{row.order.product_code} · {row.order.product_name}<br /><Typography.Text type="secondary">{row.order.specification} · {row.order.material}</Typography.Text></span> },
    { title: '订单数量', key: 'order_quantity', width: 105, render: (_, row) => qualityNumber(row.order.order_quantity) },
    { title: '状态', key: 'status', width: 95, render: (_, row) => <Tag color={ORDER_STATUS_META[row.order.status].color}>{row.order.status_display || ORDER_STATUS_META[row.order.status].text}</Tag> },
    { title: '质检数量', key: 'inspection', width: 105, render: (_, row) => row.stats?.inspection_record_count ? qualityNumber(row.stats.inspection_quantity) : '未登记' },
    { title: '当期累计出货', key: 'shipped', width: 115, render: (_, row) => qualityNumber(row.stats?.shipped_quantity) },
    { title: '全生命周期净交付 / 剩余', key: 'delivery', width: 175, render: (_, row) => row.stats ? `${qualityNumber(row.stats.net_delivered_quantity)} / ${qualityNumber(row.stats.remaining_quantity)}` : '—' },
    { title: '退货数量', key: 'returned', width: 105, render: (_, row) => <span className={row.stats?.returned_quantity ? 'quality-danger-text' : ''}>{qualityNumber(row.stats?.returned_quantity)}</span> },
    { title: '返工数量', key: 'reworked', width: 105, render: (_, row) => row.stats?.rework_record_count ? qualityNumber(row.stats.reworked_quantity) : '未登记' },
    { title: '一次合格率', key: 'first_pass', width: 120, render: (_, row) => rateText(row.stats?.first_pass_rate) },
    { title: '当期退回/出货比', key: 'return_rate', width: 145, render: (_, row) => <span className={Number(row.stats?.return_rate || 0) > 0 ? 'quality-danger-text' : ''}>{rateText(row.stats?.return_rate)}</span> },
    { title: '返工通过率', key: 'rework_pass', width: 120, render: (_, row) => rateText(row.stats?.rework_pass_rate) },
    { title: '返工次数', key: 'rework_count', width: 110, render: (_, row) => reworkCountTag(row.stats?.rework_count || 0) },
    { title: '操作', key: 'action', fixed: 'right', width: 100, render: (_, row) => <Button type="link" onClick={() => navigate(`/orders?order_id=${row.order.id}`)}>订单管理</Button> },
  ]

  const employeeColumns: TableColumnsType<QualityEmployee> = [
    { title: '工号', dataIndex: 'employee_no', fixed: 'left', width: 130, render: (value) => <strong>{value}</strong> },
    { title: '姓名', dataIndex: 'name', width: 130 },
    { title: '班组', dataIndex: 'team', width: 150, render: (value) => value || '-' },
    { title: '后道作息', key: 'shift', width: 245, render: (_, row) => row.role === 'PRODUCTION' ? '—' : shiftText(row) },
    { title: '岗位角色', dataIndex: 'role', width: 190, render: (value: QualityEmployeeRole, row) => <Space size={4} wrap>{row.production_enabled && value !== 'PRODUCTION' && <Tag color="green">前端生产</Tag>}<Tag color={ROLE_META[value]?.color}>{row.role_display || ROLE_META[value]?.text || value}</Tag></Space> },
    { title: '状态', dataIndex: 'is_active', width: 100, render: (value) => <Tag color={value ? 'success' : 'default'}>{value ? '启用' : '停用'}</Tag> },
    { title: '备注', dataIndex: 'notes', ellipsis: true, render: (value) => value || '-' },
    { title: '操作', key: 'action', fixed: 'right', width: 76, render: (_, row) => <Button disabled={readOnly} type="link" icon={<EditOutlined />} onClick={() => setEmployeeForm({ employee: row })}>编辑</Button> },
  ]

  const tableCard = <T,>(rows: T[], columns: TableColumnsType<T>, loading: boolean, rowKey: string | ((record: T) => string | number), scrollX: number, emptyText: string) => (
    <Card className="data-card" styles={{ body: { padding: 0 } }}>
      <Table<T> rowKey={rowKey} loading={loading} dataSource={rows} columns={columns} scroll={{ x: scrollX }} pagination={{ pageSize: 20, showSizeChanger: true, showTotal: (total) => `共 ${total} 条` }} locale={{ emptyText }} />
    </Card>
  )
  const renderShipmentLedger = (rows: QualityShipmentLedgerRow[], loading: boolean, emptyText: string) => <>
    {shipmentLedgerQuery.error && <Alert type="error" showIcon message="出货查询失败，不代表没有记录" description={(shipmentLedgerQuery.error as Error).message} action={<Button onClick={() => void shipmentLedgerQuery.refetch()}>重试查询</Button>} />}
    {!mobile && <Button onClick={() => setExpandedLedger((value) => !value)}>{expandedLedger ? '精简出货字段' : '显示完整出货字段（人员、退回、质检）'}</Button>}
    {mobile ? <ShipmentLedgerMobileList rows={searchUpdating ? [] : rows} loading={loading || searchUpdating} onOpen={openLedgerDetail} emptyText={emptyText} /> : <Card className="data-card" styles={{ body: { padding: 0 } }}><Table rowKey="key" loading={loading || searchUpdating} dataSource={searchUpdating ? [] : rows} columns={expandedLedger ? ledgerColumns : ledgerColumns.filter((column) => ['shipment_date', 'shipment_no', 'product', 'shipped_quantity', 'net_weight_kg', 'status', 'action'].includes(String(column.key ?? ('dataIndex' in column ? column.dataIndex : ''))))} scroll={{ x: expandedLedger ? 1765 : 965 }} pagination={false} locale={{ emptyText: loading || searchUpdating ? '正在查询出货记录…' : shipmentLedgerQuery.error ? '查询失败，请重试' : emptyText }} /></Card>}
    <Pagination current={ledgerPage} pageSize={ledgerPageSize} total={ledgerTotal} onChange={(page, pageSize) => { setLedgerPage(page); setLedgerPageSize(pageSize) }} showSizeChanger showTotal={(total) => `共 ${total} 条`} style={{ marginTop: 16 }} />
  </>

  const tabItems = [
    {
      key: 'workflow',
      label: '流程卡出货',
      children: <div className="quality-tab-content">
        {(processCardsQuery.error || unitWeightsQuery.error || batchesQuery.error || shipmentBatchOptionsQuery.error || reworkCasesQuery.error) && <Alert type="warning" showIcon style={{ marginBottom: 16 }} title="部分流程卡资料读取失败" description={((processCardsQuery.error || unitWeightsQuery.error || batchesQuery.error || shipmentBatchOptionsQuery.error || reworkCasesQuery.error) as Error).message} action={<Button onClick={() => void refreshAfterShipment()}>重试读取</Button>} />}
        <QualityShippingWorkflow orders={orders} employees={employees} processCards={processCards} processCardsTotal={processCardsTotal} processCardsLoading={processCardsQuery.isFetching} processCardsError={processCardsQuery.isError ? (processCardsQuery.error as Error).message : undefined} onRetryProcessCards={() => void processCardsQuery.refetch()} batchesLoading={batchesQuery.isFetching} batchesError={batchesQuery.isError ? (batchesQuery.error as Error).message : undefined} reworkCasesLoading={reworkCasesQuery.isFetching} reworkCasesError={reworkCasesQuery.isError ? (reworkCasesQuery.error as Error).message : undefined} shipments={shipmentOptions} batches={shipmentBatches} reworks={reworks} reworkCases={filteredReworkCases} searchText={query} loading={ordersQuery.isLoading} onOpenShipment={() => openShipmentForm()} onOpenRework={openFlowCardReturn} onOpenTimeline={() => undefined} onSubmitBatch={async (payload) => { await qualityWorkflowApi.createAndConfirmShipmentBatch(payload); refreshAfterShipmentInBackground() }} onSaveProcessCard={async (body, card) => { await (card ? qualityWorkflowApi.updateProcessCard(card.id, body) : qualityWorkflowApi.createProcessCard(body)); await processCardsQuery.refetch() }} />
        {workflowTab && <><div className="section-heading quality-shipment-ledger-heading"><div><Typography.Title level={3}>流程卡出货台账</Typography.Title><Typography.Text type="secondary">与“每日出货”使用同一套出货明细；点击出货单号可查看称重、品检员、退货和返工次数，并可修改品检员或进入出货更正。</Typography.Text></div></div>
        {renderShipmentLedger(workflowShipmentLedger, shipmentLedgerQuery.isLoading, '当前筛选条件下暂无流程卡出货记录')}</>}
        <QualityWorkflowManagement orders={orders} employees={employees} cards={processCards} unitWeights={unitWeights} weightsLoading={unitWeightsQuery.isFetching} weightsError={unitWeightsQuery.isError ? (unitWeightsQuery.error as Error).message : undefined} unitWeightsTotal={unitWeightsTotal} filtered={!!debouncedQuery} onClearFilter={() => setQuery('')} batches={shipmentBatches} batchesLoading={batchesQuery.isFetching} batchesError={batchesQuery.isError ? (batchesQuery.error as Error).message : undefined} batchesTotal={shipmentBatchesTotal} shipmentOptions={shipmentBatchOptions.length ? shipmentBatchOptions : shipmentBatches} reworkCases={filteredReworkCases} reworkCasesLoading={reworkCasesQuery.isFetching} reworkCasesError={reworkCasesQuery.isError ? (reworkCasesQuery.error as Error).message : undefined} reworkCasesTotal={reworkCasesTotal} reworkCasesPage={reworkPage} onReworkCasesPageChange={setReworkPage} onOpenReturnRework={() => setReturnReworkOpen(true)} onOpenReturnReworkDetail={setReturnReworkDetail} onOpenReturnReworkAttempt={setReturnReworkAttempt} onRefresh={refreshAfterShipment} /></div>,
    },
    {
      key: 'daily',
      label: '每日出货',
      children: <div className="quality-tab-content">
        <DailyTrend rows={summary?.daily_trend || []} loading={summaryQuery.isLoading} />
        {Boolean(summary?.totals.pending_piece_packages || summary?.totals.pending_return_piece_packages) && <Alert type="info" title="件数合计仅包含已知件数"
          description={`另有 ${summary?.totals.pending_piece_packages || 0} 包实发、${summary?.totals.pending_return_piece_packages || 0} 包实退件数待核，暂不显示合计退货率。`} />}
        <div className="section-heading"><div><Typography.Title level={3}>每日出货台账</Typography.Title><Typography.Text type="secondary">统一显示重量出货与件数出货；点击出货单号可查看或修改。</Typography.Text></div><Space wrap><OutboundLedger readOnly={readOnly} /><Button disabled={readOnly} onClick={() => openShipmentForm(undefined, 'PIECES')}>采购单件数出货（无流程卡）</Button>{supplementConfigQuery.data?.enabled && <Button onClick={() => setSupplementStart({ mode: readOnly ? 'list' : 'new' })}>无订单出货</Button>}<Button disabled={readOnly} type="primary" icon={<PlusOutlined />} onClick={() => openShipmentForm()}>新增出货</Button></Space></div>
        {supplementConfigQuery.data?.enabled && <Select aria-label="出货类型筛选" style={{ width: 170 }} allowClear placeholder="全部出货类型" value={supplementKindFilter} onChange={(value) => { setSupplementKindFilter(value); setLedgerPage(1) }} options={[{ value: 'REQUEST', label: '临时无单' }, { value: 'REPLACEMENT', label: '质量换新' }, { value: 'RESHIP', label: '原包再发' }]} />}
        {renderShipmentLedger(shipmentLedger, shipmentLedgerQuery.isLoading, '当前筛选条件下暂无出货记录')}
      </div>,
    },
    {
      key: 'reworks',
      label: '退货返工',
      children: <div className="quality-tab-content">
        <Alert className="quality-responsibility-alert" type="info" showIcon title="绩效口径分开统计" description="责任品检员记录退货责任；返工处理人记录实际返工工作量，两项不会混为同一指标。" />
        {mobile && <div className="quality-return-scan-toolbar"><Button disabled={readOnly} type="primary" icon={<QrcodeOutlined />} onClick={openFlowCardReturn}>扫码登记退货</Button><Button disabled={readOnly} onClick={() => setReplacementOpen(true)}>补卡换号</Button></div>}
        <div className="section-heading"><div><Typography.Title level={3}>流程卡退货返工追踪</Typography.Title><Typography.Text type="secondary">每批产品按流程卡独立显示“第N次退货返工”；同卡再次退回会自动接续次数，点开可看完整时间线。</Typography.Text></div><Space wrap><Button disabled={readOnly} onClick={() => setReplacementOpen(true)}>补卡换号</Button><Button disabled={readOnly} type="primary" icon={<QrcodeOutlined />} onClick={openFlowCardReturn}>扫描登记退货</Button></Space></div>
        <div className="quality-return-filter-chips" aria-label="退货返工快捷筛选">
          {[
            ['ALL', '全部'],
            ['WAITING_REWORK', '待返工'],
            ['ROUND_1', '第1次'],
            ['ROUND_2', '第2次'],
            ['ROUND_3', '第3次'],
            ['RESHIPPED', '已重新出货'],
            ['ROUND_4_PLUS', '第4次+'],
          ].map(([value, label]) => <Button key={value} type={reworkQuickFilter === value ? 'primary' : 'default'} onClick={() => setReworkQuickFilter(value)}>{label}</Button>)}
          <Button onClick={() => setReworkMoreOpen((value) => !value)}>{reworkMoreOpen ? '收起筛选' : '更多筛选'}</Button>
        </div>
        {reworkMoreOpen && <Card size="small" className="quality-return-more-filters">
          <Row gutter={[10, 10]}>
            <Col xs={24} md={8}><RangePicker style={{ width: '100%' }} value={reworkRange} onChange={(value) => setReworkRange(value?.[0] && value?.[1] ? [value[0], value[1]] : null)} placeholder={['退货开始日期', '退货结束日期']} /></Col>
            <Col xs={24} md={8}><Input allowClear value={reworkReasonFilter} onChange={(event) => setReworkReasonFilter(event.target.value)} placeholder="按主要/次要退货原因" /></Col>
            <Col xs={24} md={8}><Input allowClear value={reworkCustomerFilter} onChange={(event) => setReworkCustomerFilter(event.target.value)} placeholder="按客户筛选" /></Col>
          </Row>
        </Card>}
        {mobile
          ? <QualityReworkCaseMobileList items={filteredReworkCases} loading={reworkCasesQuery.isLoading} emptyText={keyword ? '没有符合当前搜索条件的退货返工记录' : '暂无整批退货返工记录'} onOpen={setReturnReworkDetail} onAddAttempt={setReturnReworkAttempt} />
          : tableCard(filteredReworkCases, reworkCaseColumns, reworkCasesQuery.isLoading, 'id', 1420, keyword ? '没有符合当前搜索条件的退货返工记录' : '暂无整批退货返工记录')}
        <Pagination current={reworkPage} total={reworkCasesTotal} pageSize={50} showSizeChanger={false} onChange={setReworkPage} showTotal={(total) => `共 ${total} 条客户退回记录`} />
        <div className="quality-return-manual-fallback"><Typography.Text type="secondary">旧数据没有流程卡或首次扫码无法找到原出货？</Typography.Text><Button disabled={readOnly} type="link" onClick={() => setReturnReworkOpen(true)}>登记整批退货返工（手工选择原出货）</Button></div>
        <div className="quality-legacy-reworks"><div className="section-heading"><div><Typography.Title level={4}>件数退货返工（无流程卡）</Typography.Title><Typography.Text type="secondary">选择原件数出货，按退回件数回冲原采购单；可修改记录并在退货后重新出货。</Typography.Text></div><Button disabled={readOnly} onClick={() => setPieceReturnForm({})}>登记件数退货（无流程卡）</Button></div>{tableCard(reworks, reworkColumns, reworksQuery.isLoading, 'id', 1350, '暂无件数退货记录')}</div>
      </div>,
    },
    {
      key: 'orders',
      label: '订单统计',
      children: <div className="quality-tab-content">
        <div className="section-heading"><div><Typography.Title level={3}>订单质量表现</Typography.Title><Typography.Text type="secondary">订单基础资料统一在“订单管理”维护，本页只汇总质检、出货、退货和返工表现。</Typography.Text></div><Button type="primary" onClick={() => navigate('/orders')}>前往订单管理</Button></div>
        {tableCard(orderRows, orderColumns, ordersQuery.isLoading || summaryQuery.isLoading, (row) => row.order.id, 1510, '暂无订单批次')}
      </div>,
    },
    {
      key: 'employees',
      label: '员工档案',
      children: <div className="quality-tab-content">
        <div className="section-heading"><div><Typography.Title level={3}>统一员工档案</Typography.Title><Typography.Text type="secondary">使用唯一工号维护生产、品检和返工岗位；同一员工可以同时拥有多个岗位。</Typography.Text></div><Button disabled={readOnly} type="primary" icon={<PlusOutlined />} onClick={() => setEmployeeForm({})}>新增员工</Button></div>
        {!!pendingIdentityQuery.data?.length && <Card size="small" style={{ marginBottom: 16 }} title={<span><WarningOutlined /> 历史生产姓名待确认</span>}><Typography.Paragraph type="secondary">系统没有猜测同名员工。请按工号确认；如果确实是不同的人，可保留为独立员工。</Typography.Paragraph><Table rowKey="id" size="small" pagination={false} dataSource={pendingIdentityQuery.data} columns={[{ title: '历史姓名', dataIndex: 'source_name' }, { title: '临时档案', render: (_, row) => `${row.temporary_employee.employee_no} · ${row.temporary_employee.name}` }, { title: '可能匹配', render: (_, row) => <Space wrap>{row.candidates.map((candidate) => <Button key={candidate.id} type="link" loading={resolveIdentityMutation.isPending} onClick={() => resolveIdentityMutation.mutate({ matchId: row.id, employeeId: candidate.id })}>{candidate.employee_no} · {candidate.name}</Button>)}<Button type="link" loading={resolveIdentityMutation.isPending} onClick={() => resolveIdentityMutation.mutate({ matchId: row.id, employeeId: row.temporary_employee.id })}>保留为独立员工</Button></Space> }]} /> </Card>}
        {tableCard(filteredEmployees, employeeColumns, employeesQuery.isLoading, 'id', 1095, '暂无员工档案')}
      </div>,
    },
  ]

  // The additive一期 endpoints may be absent during a rolling deployment.
  // Their errors are shown inside the workflow tab, while the legacy quality
  // dashboard remains usable.
  const resetFilters = () => {
    setRange([dayjs().startOf('month'), dayjs()])
    setDueRange(null)
    setQuery('')
    setShipmentStatus('CONFIRMED')
    setOrderStatus('')
    setDeliveryStatus('')
    setSpecificationFilter('')
    setMaterialFilter('')
    setInspectorFilter(undefined)
    setOrdering('-shipment_date')
  }

  const anyError = summaryQuery.error || employeesQuery.error || ordersQuery.error || shipmentLedgerQuery.error || reworksQuery.error
  const analysisLink = canManageBusiness ? `/analytics?date_from=${dateFrom}&date_to=${dateTo}&tab=quality` : ''

  return (
    <div className="page-container quality-page">
      {linkedBatchQuery.isLoading && <Alert type="info" title="正在读取指定出货单…" />}
      {linkedBatchQuery.isError && <Alert type="error" title="指定出货单读取失败" description={(linkedBatchQuery.error as Error).message} action={<Button onClick={() => void linkedBatchQuery.refetch()}>重试</Button>} />}
      {linkedReworkQuery.isPending && linkedReworkId && <Alert type="info" title="正在读取指定退回单…" />}
      {linkedReworkQuery.isError && <Alert type="error" title="指定退回单无法读取，不是普通无匹配" description={(linkedReworkQuery.error as Error).message} action={<Button onClick={() => void linkedReworkQuery.refetch()}>重试原单</Button>} />}
      <PageTitle
        title="品检出货与退货返工"
        description="记录每日质检与出货、每次退货返工和订单批次。"
        extra={<Button disabled={readOnly} type="primary" icon={<PlusOutlined />} onClick={() => openShipmentForm()}>新增出货 / 扫码出货</Button>}
      />

      <Card size="small" className="quality-operation-actions" title="现场操作"><Space wrap>{(sourceReturn || analysisLink) && <Button href={sourceReturn || analysisLink}>{sourceReturn ? '返回原来源筛选' : '查看本期品检分析'}</Button>}<Button disabled={readOnly} onClick={() => openShipmentForm(undefined, 'PIECES')}>采购单件数出货（无流程卡）</Button><Button disabled={readOnly} onClick={() => setPieceReturnForm({})}>登记件数退货（无流程卡）</Button><Button disabled={readOnly} icon={<QrcodeOutlined />} onClick={openFlowCardReturn}>扫码登记退货</Button><Button disabled={readOnly} onClick={() => setReturnReworkOpen(true)}>登记整批退货返工（无扫码）</Button></Space></Card>
      <Typography.Title level={4}>历史查询</Typography.Title>
      <Card className="filter-card quality-filter-card">
        <div className="quality-filter-row">
          <RangePicker allowClear={false} value={range} onChange={(value) => value?.[0] && value?.[1] && setRange([value[0], value[1]])} placeholder={['出货开始日期', '出货结束日期']} />
          <Input allowClear prefix={<SearchOutlined />} placeholder="搜索出货单、流程卡号、订单、产品、规格、材质或品检员" value={query} onChange={(event) => setQuery(event.target.value)} />
          <Select value={shipmentStatus} onChange={setShipmentStatus} options={[{ value: 'CONFIRMED', label: '已确认出货' }, { value: 'DRAFT', label: '草稿 / 待确认' }, { value: 'VOID', label: '已作废' }]} />
        </div>
        <Typography.Paragraph type="secondary">出货列表受日期和状态筛选；在流程卡上点击“出货追溯”可查看全部历史。卡号片段至少4位，仅查询、不自动绑定。</Typography.Paragraph>
        <Button onClick={() => setMoreFilters((value) => !value)}>{moreFilters ? '收起更多筛选' : '更多筛选（规格、材质、人员、交期）'}</Button>
        {moreFilters && <>
        <div className="quality-filter-row">
          <RangePicker allowClear value={dueRange} onChange={(value) => setDueRange(value?.[0] && value?.[1] ? [value[0], value[1]] : null)} placeholder={['交期开始', '交期结束']} />
          <AutoComplete allowClear value={specificationFilter} onChange={setSpecificationFilter} options={specificationOptions.map((value) => ({ value }))} placeholder="填写/选择规格" filterOption={(input, option) => String(option?.value || '').toLowerCase().includes(input.toLowerCase())} />
          <AutoComplete allowClear value={materialFilter} onChange={setMaterialFilter} options={materialOptions.map((value) => ({ value }))} placeholder="填写/选择材质" filterOption={(input, option) => String(option?.value || '').toLowerCase().includes(input.toLowerCase())} />
        </div>
        <div className="quality-filter-row">
          <Select allowClear value={deliveryStatus || undefined} onChange={(value) => setDeliveryStatus(value || '')} placeholder="按关联订单出货进度筛选" options={[{ value: 'PARTIAL', label: '部分出货' }, { value: 'SHIPPED', label: '已完成出货' }, { value: 'CANCELLED', label: '订单已取消' }]} />
          <Select value={ordering} onChange={setOrdering} options={[{ value: '-shipment_date', label: '出货日期：新到旧' }, { value: 'shipment_date', label: '出货日期：旧到新' }, { value: 'due_date', label: '交期：早到晚' }, { value: '-due_date', label: '交期：晚到早' }]} />
          <Space className="quality-filter-actions"><Typography.Text type="secondary">出货区间：{dateFrom} 至 {dateTo}</Typography.Text><Button icon={<ReloadOutlined />} onClick={resetFilters}>重置筛选</Button></Space>
        </div>
        <div className="quality-filter-row">
          <Select allowClear value={inspectorFilter} onChange={setInspectorFilter} showSearch optionFilterProp="label" placeholder="按品检员筛选（可清空）" options={employees.filter((employee) => ['INSPECTOR', 'BOTH'].includes(employee.role)).map((employee) => ({ value: employee.id, label: `${employee.employee_no} · ${employee.name}` }))} />
          <Select allowClear value={orderStatus || undefined} onChange={(value) => setOrderStatus(value || '')} placeholder="按订单状态筛选" options={[{ value: 'OPEN', label: '进行中订单' }, { value: 'COMPLETED', label: '已完成订单' }, { value: 'CANCELLED', label: '已取消订单' }]} />
        </div>
        </>}
        <Space wrap>{specificationFilter && <Tag closable onClose={() => setSpecificationFilter('')}>规格 {specificationFilter}</Tag>}{materialFilter && <Tag closable onClose={() => setMaterialFilter('')}>材质 {materialFilter}</Tag>}{inspectorFilter && <Tag closable onClose={() => setInspectorFilter(undefined)}>品检员 {employees.find((item) => item.id === inspectorFilter)?.name || inspectorFilter}</Tag>}{dueRange && <Tag closable onClose={() => setDueRange(null)}>交期 {dueDateFrom} 至 {dueDateTo}</Tag>}{orderStatus && <Tag closable onClose={() => setOrderStatus('')}>订单状态 {ORDER_STATUS_META[orderStatus as keyof typeof ORDER_STATUS_META]?.text}</Tag>}{deliveryStatus && <Tag closable onClose={() => setDeliveryStatus('')}>出货进度 {deliveryStatus}</Tag>}</Space>
      </Card>

      {anyError && <Alert className="quality-page-alert" type="error" showIcon title="部分品检数据读取失败" description={(anyError as Error).message} />}

      {summaryQuery.isPending && <Skeleton active paragraph={{ rows: 1 }} />}
      {summaryQuery.isSuccess && <Row gutter={[14, 14]} className="quality-kpis">
        <Col xs={12} md={6}><Card className="quality-kpi inspection"><Statistic title="质检数量" value={totals?.inspection_record_count ? totals.inspection_quantity : '未登记'} suffix={totals?.inspection_record_count ? '件' : undefined} prefix={<AuditOutlined />} /><span>一次合格率 {rateText(totals?.first_pass_rate)}</span></Card></Col>
        <Col xs={12} md={6}><Card className="quality-kpi shipment"><Statistic title="出货数量" value={totals?.shipped_quantity || 0} suffix="件" prefix={<SendOutlined />} /><span>共 {qualityNumber(totals?.shipment_count)} 批出货</span></Card></Col>
        <Col xs={12} md={6}><Card className="quality-kpi return"><Statistic title="退货数量" value={totals?.returned_quantity || 0} suffix="件" prefix={<WarningOutlined />} /><span>当期退回/出货比 {rateText(totals?.return_rate)}</span></Card></Col>
        <Col xs={12} md={6}><Card className="quality-kpi rework"><Statistic title="返工处理数量" value={totals?.rework_record_count ? totals.reworked_quantity : '未登记'} suffix={totals?.rework_record_count ? '件' : undefined} prefix={<CheckCircleOutlined />} /><span>返工通过率 {rateText(totals?.rework_pass_rate)}</span></Card></Col>
      </Row>}
      {!!shipmentAttribution && (shipmentAttribution.unassigned_employee_quantity > 0 || shipmentAttribution.collaborative_unallocated_quantity > 0 || shipmentAttribution.other_unattributed_quantity > 0) && <Alert
        className="quality-page-alert"
        type="warning"
        showIcon
        title="员工出货归属尚未完全登记"
        description={`全厂出货 ${qualityNumber(shipmentAttribution.factory_shipped_quantity)} 件 = 已归属员工 ${qualityNumber(shipmentAttribution.employee_attributed_quantity)} 件 + 未填写人员 ${qualityNumber(shipmentAttribution.unassigned_employee_quantity)} 件 + 协作未分摊 ${qualityNumber(shipmentAttribution.collaborative_unallocated_quantity)} 件${shipmentAttribution.other_unattributed_quantity ? ` + 其他待核对 ${qualityNumber(shipmentAttribution.other_unattributed_quantity)} 件` : ''}。未填写或协作不明的数量不会被平均猜给员工。`}
      />}

      <Card className="quality-tabs-card data-card">
        <Tabs activeKey={activeTab} onChange={setActiveTab} items={tabItems} />
      </Card>

      {/* Keep weighted shipping as the default and explicitly route pieces. */}
      <QualityShipmentDrawer
        key={`shipment-session-${shipmentSessionKey}`}
        open={!!shipmentForm}
        shipment={shipmentForm?.shipment}
        mode={shipmentForm?.mode}
        orders={orders}
        employees={employees}
        existingShipments={shipmentOptions}
        existingBatches={shipmentBatchOptions.length ? shipmentBatchOptions : shipmentBatches}
        resetKey={shipmentSessionKey}
        onOpenSupplement={supplementConfigQuery.data?.enabled ? (code) => {
          setShipmentForm(undefined); setResumeReturnAfterShipment(false)
          setSupplementStart({ mode: 'new', code })
        } : undefined}
        onClose={() => {
          setShipmentForm(undefined)
          setResumeReturnAfterShipment(false)
        }}
        onSubmit={(payload) => qualityWorkflowApi.createAndConfirmShipmentBatch(payload)}
        onSaved={async (result) => {
          refreshAfterShipmentInBackground()
          if (resumeReturnAfterShipment) {
            const status = result && typeof result === 'object' && 'status' in result ? String(result.status || '').toUpperCase() : ''
            if (status === 'CONFIRMED') {
              setResumeReturnAfterShipment(false)
              setReturnReworkOpen(true)
            } else {
              message.info('原出货目前仍是草稿；请先确认出货，确认成功后才能选择整批退货。')
            }
          }
        }}
      />
      <QualityReworkDrawer open={!!pieceReturnForm} rework={pieceReturnForm?.rework} shipments={shipmentOptions} employees={employees} onClose={() => setPieceReturnForm(undefined)} />
      <ShipmentBatchReviewDrawer
        open={!!batchReviewItem || !!linkedBatchQuery.data && !!linkedBatchId}
        item={batchReviewItem || linkedBatchQuery.data}
        employees={employees}
        onClose={() => { setBatchReviewItem(undefined); setLinkedBatchId(undefined) }}
        onSaved={async () => refreshAfterShipmentInBackground()}
        onAmend={(item) => {
          setBatchReviewItem(undefined)
          setLinkedBatchId(undefined)
          setBatchAmendItem(item)
        }}
      />
      <QualityWeightShipmentDrawer
        open={!!batchAmendItem}
        batch={batchAmendItem}
        amendConfirmed
        orders={orders}
        employees={employees}
        existingBatches={shipmentBatchOptions.length ? shipmentBatchOptions : shipmentBatches}
        onClose={() => setBatchAmendItem(undefined)}
        onSaved={async () => refreshAfterShipmentInBackground()}
      />
      <QualityReturnReworkDrawer
        open={returnReworkOpen}
        employees={employees}
        onClose={() => setReturnReworkOpen(false)}
        onBackfillShipment={() => {
          setReturnReworkOpen(false)
          setResumeReturnAfterShipment(true)
          openShipmentForm()
        }}
        onSaved={refreshAfterReturn}
      />
      <QualityFlowCardReturnDrawer
        key={`flow-card-return-session-${flowCardReturnSessionKey}`}
        open={flowCardReturnOpen}
        employees={employees}
        onClose={() => setFlowCardReturnOpen(false)}
        onBackfillShipment={() => {
          setFlowCardReturnOpen(false)
          setResumeReturnAfterShipment(true)
          openShipmentForm()
        }}
        onSaved={refreshAfterReturn}
      />
      <QualityProcessCardReplacementDrawer open={replacementOpen} onClose={() => setReplacementOpen(false)} onSaved={refreshAfterCardReplacement} />
      <QualityReturnReworkAttemptDrawer open={!!returnReworkAttempt} item={returnReworkAttempt} employees={employees} onClose={() => setReturnReworkAttempt(undefined)} onSaved={refreshAfterReworkAttempt} />
      <QualityReworkCaseDetailDrawer open={!!returnReworkDetail || Boolean(linkedReworkId && linkedReworkQuery.data)} item={returnReworkDetail || linkedReworkQuery.data} employees={employees} onClose={() => { setReturnReworkDetail(undefined); setLinkedReworkId(undefined) }} onAddAttempt={setReturnReworkAttempt} onSaved={refreshAfterReturnChange} />
      <QualityEmployeeDrawer open={!!employeeForm} employee={employeeForm?.employee} onClose={() => setEmployeeForm(undefined)} />
      {supplementStart && supplementConfigQuery.data?.enabled && <QualitySupplements
        start={supplementStart}
        employees={employees}
        canReconcile={Boolean(supplementConfigQuery.data.can_reconcile)}
        readOnly={readOnly}
        onClose={() => setSupplementStart(undefined)}
        onSaved={() => {
          void queryClient.invalidateQueries({ predicate: ({queryKey}) => ['orders', 'order-overview', 'order-overview-summary', 'operations', 'analytics'].includes(String(queryKey[0]))
            || (queryKey[0] === 'quality' && ['summary', 'shipment-ledger', 'supplement-origins', 'supplement-list'].includes(String(queryKey[1]))) })
        }}
        onReturn={(id) => { setSupplementStart(undefined); setLinkedReworkId(id) }}
        onOriginal={(id) => { setSupplementStart(undefined); setLinkedBatchId(id) }}
      />}
    </div>
  )
}
import { useBusinessReturn } from '../navigation'
