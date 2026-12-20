import { AlertOutlined, ClockCircleOutlined, DownloadOutlined, FileExcelOutlined, MoreOutlined, PlusOutlined, SearchOutlined, ToolOutlined } from '@ant-design/icons'
import { Alert, App, Button, Card, Col, DatePicker, Dropdown, Empty, Grid, Input, Pagination, Progress, Row, Select, Skeleton, Space, Statistic, Table, Tag, Typography } from 'antd'
import type { TableColumnsType } from 'antd'
import { useQuery } from '@tanstack/react-query'
import dayjs from 'dayjs'
import { useEffect, useMemo, useRef, useState } from 'react'
import { moldApi, productionApi, productionImportApi, toList } from '../api/client'
import { CompleteAndPutawayDrawer } from '../components/CompleteAndPutawayDrawer'
import { MountedMoldActionsDrawer } from '../components/MountedMoldActionsDrawer'
import { OperationDrawer, type MoldAction } from '../components/OperationDrawer'
import { PageTitle } from '../components/PageTitle'
import { ProductionBoard } from '../components/ProductionBoard'
import { ProductionLedgerImportDrawer } from '../components/ProductionLedgerImportDrawer'
import { ProductionLedgerBoard } from '../components/ProductionLedgerBoard'
import { ProductionLogDrawer } from '../components/ProductionLogDrawer'
import { ProductionPlanBoard } from '../components/ProductionPlanBoard'
import { ProductionRunDrawer } from '../components/ProductionRunDrawer'
import { QuickMountDrawer } from '../components/QuickMountDrawer'
import { StationStartDrawer } from '../components/StationStartDrawer'
import { formatProductionDate, isKeyboardActivationKey, productionReminderKey, productionStationGroupLabel, productionStationNumber } from '../production'
import type { ApiList, MoldAsset, ProductionBoardStation, ProductionMold, ProductionRun, ProductionRunStatus, ProductionStation } from '../types'
import { moldModelOf } from '../types'
import { useCanManageBusiness, useReadOnly } from '../access'

const STATUS_META: Record<ProductionRunStatus, { text: string; color: string }> = {
  PLANNED: { text: '待上机', color: 'blue' },
  RUNNING: { text: '生产中', color: 'processing' },
  PAUSED_ON_MACHINE: { text: '暂停·模具在机', color: 'warning' },
  PAUSED_UNLOADED: { text: '暂停·已下机', color: 'warning' },
  COMPLETED: { text: '已完成', color: 'success' },
  CANCELLED: { text: '已取消', color: 'default' },
}

function numberText(value: number | string | null | undefined, digits = 2) {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed.toLocaleString('zh-CN', { maximumFractionDigits: digits }) : '0'
}

function statusTag(status: ProductionRunStatus) {
  const meta = STATUS_META[status]
  return <Tag color={meta.color}>{meta.text}</Tag>
}

function settlementProfit(record: ProductionRun) {
  if (record.is_settled) {
    return <strong className={Number(record.profit) < 0 ? 'negative-value' : 'profit-value'}>¥{numberText(record.profit)}</strong>
  }
  if (record.status === 'PLANNED' || (record.status === 'CANCELLED' && !record.loaded_at)) return <Typography.Text type="secondary">-</Typography.Text>
  return <Tag color="warning">待结算</Tag>
}

export function ProductionPage() {
  const readOnly = useReadOnly()
  const canManageBusiness = useCanManageBusiness()
  const { message, notification } = App.useApp()
  const screens = Grid.useBreakpoint()
  const mobile = screens.md === false
  const [date, setDate] = useState(dayjs())
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState<ProductionRunStatus | ''>('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [formTarget, setFormTarget] = useState<{ run?: ProductionRun; station?: ProductionStation; mold?: ProductionMold; initialStatus?: ProductionRunStatus }>()
  const [selectedRun, setSelectedRun] = useState<ProductionRun>()
  const mountHistory = useQuery({
    queryKey: ['production', 'mount-history', selectedRun?.id, selectedRun?.status],
    enabled: !!(selectedRun?.mold && selectedRun.loaded_at),
    queryFn: () => productionApi.recordAudits(selectedRun!.id),
    select: rows => rows.filter(row => row.after?.mount_confirmation),
  })
  const [completePutawayRun, setCompletePutawayRun] = useState<ProductionRun>()
  const [mountedStation, setMountedStation] = useState<ProductionBoardStation>()
  const [startStation, setStartStation] = useState<ProductionBoardStation>()
  const [quickMount, setQuickMount] = useState<{ station: ProductionBoardStation; continueToProduction: boolean; open: boolean }>()
  const [moldOperation, setMoldOperation] = useState<{ mold: MoldAsset; action: MoldAction }>()
  const [importOpen, setImportOpen] = useState(false)
  const notified = useRef(new Set<string>())
  const dateText = date.format('YYYY-MM-DD')

  const boardQuery = useQuery({
    queryKey: ['production', 'board'],
    queryFn: () => productionApi.board(60),
    refetchInterval: 30_000,
    refetchIntervalInBackground: true,
  })
  const summaryQuery = useQuery({
    queryKey: ['production', 'summary', dateText],
    queryFn: () => productionApi.summary({ date_from: dateText, date_to: dateText }),
  })
  const runsQuery = useQuery({
    queryKey: ['production', 'runs', { dateText, query, status, page, pageSize }],
    queryFn: () => productionApi.listRuns({
      q: query || undefined,
      status: status || undefined,
      date_from: dateText,
      date_to: dateText,
      page,
      page_size: pageSize,
    }),
  })

  useEffect(() => {
    const stations = boardQuery.data?.groups.flatMap((group) => group.stations) || []
    stations.filter((station) => station.run && ['DUE_SOON', 'OVERDUE'].includes(station.reminder_status)).forEach((station) => {
      const key = productionReminderKey(station.run!, station.reminder_status)
      if (notified.current.has(key)) return
      notified.current.add(key)
      notification[station.reminder_status === 'OVERDUE' ? 'error' : 'warning']({
        title: station.reminder_status === 'OVERDUE' ? '换模时间已超时' : '即将到换模时间',
        description: `${productionStationGroupLabel(station.group)} ${productionStationNumber(station)}号机台 · ${station.run!.order_no}`,
        placement: 'topRight',
      })
    })
  }, [boardQuery.data, notification])

  const payload = runsQuery.data
  const rows = payload ? toList(payload) : []
  const total = Array.isArray(payload) ? payload.length : (payload as ApiList<ProductionRun> | undefined)?.count || 0
  const reminderStations = useMemo(() => (
    boardQuery.data?.groups.flatMap((group) => group.stations).filter((station) => ['DUE_SOON', 'OVERDUE'].includes(station.reminder_status)) || []
  ), [boardQuery.data])

  const showRun = async (run: Pick<ProductionRun, 'id'>) => {
    try {
      setSelectedRun(await productionApi.detailRun(run.id))
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  const openStation = (station: ProductionBoardStation) => {
    if (station.run?.status === 'RUNNING') void showRun(station.run)
    else if (readOnly) message.info('只读账号不能登记机台操作；可从记录列表查看生产资料。')
    else if (station.mounted_molds?.length) setMountedStation(station)
    else setStartStation(station)
  }

  const operateMountedMold = async (mold: ProductionMold, action: 'putaway' | 'send-out') => {
    try {
      const detail = await moldApi.detail(mold.id)
      setMountedStation(undefined)
      setMoldOperation({ mold: detail, action })
    } catch (error) {
      message.error((error as Error).message)
    }
  }

  const continueWithProduction = (mold: MoldAsset): ProductionMold => {
    const model = moldModelOf(mold)
    return {
      id: mold.id,
      asset_code: mold.asset_code,
      model_code: model?.code || '-',
      product_name: model?.product_name || '',
      status: mold.status,
    }
  }

  const columns: TableColumnsType<ProductionRun> = [
    { title: '机台', key: 'station', fixed: 'left', width: 105, render: (_, record) => <strong>{record.station ? `${productionStationGroupLabel(record.station.group)}-${productionStationNumber(record.station)}号` : '待补录'}</strong> },
    { title: '订单编号', dataIndex: 'order_no', fixed: 'left', width: 185, render: (value, record) => <Button type="link" className="table-primary-link" onClick={() => void showRun(record)}>{value}</Button> },
    { title: '规格 / 材质', key: 'product', width: 210, render: (_, record) => <span>{record.specification}<br /><Typography.Text type="secondary">{record.material}</Typography.Text>{record.mold && <><br /><Typography.Text type="secondary">模具 {record.mold.model_code} · {record.mold.asset_code}</Typography.Text></>}</span> },
    { title: '状态', dataIndex: 'status', width: 95, render: statusTag },
    { title: '上模时间', dataIndex: 'loaded_at', width: 145, render: (value) => formatProductionDate(value, 'MM-DD HH:mm') },
    { title: '预计换模', dataIndex: 'expected_change_at', width: 145, render: (value) => formatProductionDate(value, 'MM-DD HH:mm') },
    { title: '订单累计模数', key: 'molds', width: 135, render: (_, record) => `${numberText(record.produced_mold_count, 0)} / ${numberText(record.planned_mold_count, 0)}` },
    { title: '订单累计进度', dataIndex: 'progress_percent', width: 145, render: (value) => <Progress percent={Math.round(Number(value || 0))} size="small" /> },
    { title: '订单累计工时', dataIndex: 'actual_hours', width: 115, render: (value) => `${numberText(value)}h` },
    { title: '结算利润', key: 'settlement_profit', width: 125, hidden: !canManageBusiness, render: (_, record) => settlementProfit(record) },
    {
      title: '操作', key: 'actions', fixed: 'right', width: 70,
      render: (_, record) => (
        <Dropdown trigger={['click']} menu={{ items: [
          { key: 'detail', label: canManageBusiness ? '日报 / 完工结算' : readOnly ? '查看生产记录' : '查看生产日报' },
          { key: 'flow-cards', label: <a href={`/flow-cards?run_id=${record.id}&return_to=${encodeURIComponent(location.pathname + location.search)}`}>工序流转卡</a> },
          ...(!readOnly ? [{ key: 'edit', label: '编辑生产资料' }] : []),
        ], onClick: ({ key }) => { if (key === 'flow-cards') return; return key === 'edit' ? setFormTarget({ run: record }) : void showRun(record) } }}>
          <Button type="text" icon={<MoreOutlined />} aria-label="生产记录操作" />
        </Dropdown>
      ),
    },
  ]

  const boardCounts = boardQuery.data?.counts
  const summary = summaryQuery.data
  return (
    <div className="page-container production-page">
      <PageTitle
        title="前端生产管理"
        description="按当前启用机台展示实时生产、换模提醒和待上机计划；可跳过订单直接试模，也可原子完成生产并下机归位。"
        extra={!readOnly && <Space wrap><Button type="primary" icon={<PlusOutlined />} onClick={() => setFormTarget({ initialStatus: 'PLANNED' })}>网页手工新增生产任务</Button><Button icon={<PlusOutlined />} onClick={() => setFormTarget({ initialStatus: 'RUNNING' })}>直接登记已上机任务</Button><Button type="text" icon={<FileExcelOutlined />} onClick={() => setImportOpen(true)}>历史生产 Excel 补录</Button></Space>}
      />

      {boardQuery.isError && <Alert type="error" showIcon title="实时机台看板读取失败" description={(boardQuery.error as Error).message} />}
      {reminderStations.length > 0 && (
        <Alert
          className="changeover-alert"
          type={reminderStations.some((item) => item.reminder_status === 'OVERDUE') ? 'error' : 'warning'}
          showIcon
          icon={<AlertOutlined />}
          title={`当前有 ${reminderStations.length} 台机台需要关注换模`}
          description={<Space wrap>{reminderStations.map((station) => <Button size="small" key={station.id} onClick={() => openStation(station)}>{productionStationGroupLabel(station.group)}-{productionStationNumber(station)}号机台 · {station.run?.order_no}</Button>)}</Space>}
        />
      )}

      <Row gutter={[14, 14]} className="production-kpis">
        <Col xs={12} md={6}><Card className="production-kpi running"><Statistic title="看板登记占用" value={boardCounts?.occupied ?? (boardQuery.isError ? '读取失败' : '读取中')} suffix={boardCounts ? '台' : undefined} prefix={<ToolOutlined />} /></Card></Col>
        <Col xs={12} md={6}><Card className="production-kpi warning"><Statistic title="1小时内换模" value={boardCounts?.due_soon ?? (boardQuery.isError ? '读取失败' : '读取中')} suffix={boardCounts ? '台' : undefined} prefix={<ClockCircleOutlined />} /></Card></Col>
        <Col xs={12} md={6}><Card className="production-kpi overdue"><Statistic title="已超时" value={boardCounts?.overdue ?? (boardQuery.isError ? '读取失败' : '读取中')} suffix={boardCounts ? '台' : undefined} prefix={<AlertOutlined />} /></Card></Col>
        <Col xs={12} md={6}><Card className="production-kpi profit"><Statistic title={`${date.format('M月D日')}已登记生产模数`} value={summaryQuery.isError ? '读取失败' : !summary ? '读取中' : summary.production_record_count ? summary.produced_mold_count : '未登记'} suffix={summary?.production_record_count && !summaryQuery.isError ? '模' : undefined} /></Card></Col>
      </Row>

      <ProductionBoard board={boardQuery.data} loading={boardQuery.isLoading} onStationClick={openStation} />
      <ProductionPlanBoard board={boardQuery.data} loading={boardQuery.isLoading} onPlanClick={(station) => station.run && void showRun(station.run)} />
      <ProductionLedgerBoard />

      <section className="production-record-section">
        <div className="section-heading">
          <div><Typography.Title level={3}>每日生产台账</Typography.Title><Typography.Text type="secondary">按日期查看订单与人员日报。模数、进度和工时为订单累计。</Typography.Text></div>
          <Button icon={<DownloadOutlined />} href={productionImportApi.templateUrl}>下载填写模板</Button>
        </div>
        <Card className="filter-card production-filter-card">
          <div className="production-filter-row">
            <DatePicker value={date} allowClear={false} onChange={(value) => { if (value) { setDate(value); setPage(1) } }} />
            <Input allowClear prefix={<SearchOutlined />} placeholder="搜索订单、规格、材质或模具" value={query} onChange={(event) => { setQuery(event.target.value); setPage(1) }} />
            <Select value={status} onChange={(value) => { setStatus(value); setPage(1) }} options={[
              { value: '', label: '全部状态' },
              { value: 'PLANNED', label: '待上机' },
              { value: 'RUNNING', label: '生产中' },
              { value: 'PAUSED_ON_MACHINE', label: '暂停（模具在机）' },
              { value: 'PAUSED_UNLOADED', label: '暂停（已下机）' },
              { value: 'COMPLETED', label: '已完成' },
              { value: 'CANCELLED', label: '已取消' },
            ]} />
          </div>
        </Card>

        {mobile ? (
          <div className="production-mobile-list">
            {runsQuery.isLoading ? <Card><Skeleton active /></Card> : rows.length ? rows.map((record) => (
              <Card
                key={record.id}
                className="mobile-record-card production-mobile-card"
                role="button"
                tabIndex={0}
                aria-label={`查看生产订单 ${record.order_no}`}
                onClick={() => void showRun(record)}
                onKeyDown={(event) => {
                  if (!isKeyboardActivationKey(event.key)) return
                  event.preventDefault()
                  void showRun(record)
                }}
              >
                <div className="record-card-heading"><Typography.Title level={4}>{record.order_no}</Typography.Title>{statusTag(record.status)}</div>
                <Typography.Text>{record.station ? `${productionStationGroupLabel(record.station.group)}-${productionStationNumber(record.station)}号机台` : '机台待补录'} · {record.specification} · {record.material}</Typography.Text>
                {record.mold && <Typography.Text type="secondary">模具 {record.mold.model_code} · {record.mold.asset_code}</Typography.Text>}
                <div className="mobile-production-times"><span>上模 {formatProductionDate(record.loaded_at, 'MM-DD HH:mm')}</span><span>换模 {formatProductionDate(record.expected_change_at, 'MM-DD HH:mm')}</span></div>
                <Progress percent={Math.round(Number(record.progress_percent || 0))} size="small" />
                <div className="mobile-production-footer"><span>累计模数 {numberText(record.produced_mold_count, 0)}/{numberText(record.planned_mold_count, 0)}</span>{canManageBusiness && <span>{settlementProfit(record)}</span>}</div>
              </Card>
            )) : <Empty description="当日暂无生产记录" />}
            {total > pageSize && <Pagination current={page} pageSize={pageSize} total={total} onChange={setPage} showSizeChanger={false} />}
          </div>
        ) : (
          <Card className="data-card" styles={{ body: { padding: 0 } }}>
            <Table
              rowKey="id"
              loading={runsQuery.isLoading}
              dataSource={rows}
              columns={columns}
              scroll={{ x: 1420 }}
              pagination={{ current: page, pageSize, total, showSizeChanger: true, showTotal: (value) => `共 ${value} 条`, onChange: (next, size) => { setPage(next); setPageSize(size) } }}
            />
          </Card>
        )}
      </section>

      <ProductionRunDrawer open={!!formTarget} run={formTarget?.run} station={formTarget?.station} mountedMold={formTarget?.mold} initialStatus={formTarget?.initialStatus} onClose={() => setFormTarget(undefined)} onSuccess={(result) => setSelectedRun(result)} />
      <ProductionLogDrawer
        open={!!selectedRun}
        run={selectedRun}
        mountHistory={mountHistory.data}
        mountHistoryError={mountHistory.isError}
        onClose={() => setSelectedRun(undefined)}
        onRunChange={setSelectedRun}
        onEdit={(run) => { setSelectedRun(undefined); setFormTarget({ run }) }}
        onRequestCompleteAndPutaway={(run) => {
          setSelectedRun(undefined)
          setCompletePutawayRun(run)
        }}
      />
      <MountedMoldActionsDrawer
        open={!!mountedStation}
        station={mountedStation}
        onClose={() => setMountedStation(undefined)}
        onCreateProduction={(mold) => {
          setMountedStation(undefined)
          setFormTarget({ station: mountedStation, mold, initialStatus: 'RUNNING' })
        }}
        onViewPlan={(run) => {
          setMountedStation(undefined)
          void showRun(run)
        }}
        onPutaway={(mold) => void operateMountedMold(mold, 'putaway')}
        onSendOut={(mold) => void operateMountedMold(mold, 'send-out')}
      />
      <StationStartDrawer
        open={!!startStation}
        station={startStation}
        onClose={() => setStartStation(undefined)}
        onQuickMount={(continueToProduction) => {
          if (!startStation) return
          setQuickMount({ station: startStation, continueToProduction, open: true })
          setStartStation(undefined)
        }}
        onCreatePlan={() => {
          if (!startStation) return
          if (startStation.run?.status === 'PLANNED') void showRun(startStation.run)
          else setFormTarget({ station: startStation, initialStatus: 'PLANNED' })
          setStartStation(undefined)
        }}
      />
      <QuickMountDrawer
        open={quickMount?.open || false}
        station={quickMount?.station}
        continueToProduction={quickMount?.continueToProduction}
        onClose={() => setQuickMount((current) => current ? { ...current, open: false } : current)}
        onAfterOpenChange={(isOpen) => {
          if (!isOpen) setQuickMount(undefined)
        }}
        onSuccess={(mold) => {
          const target = quickMount
          if (target?.continueToProduction) {
            setFormTarget({
              station: target.station,
              mold: continueWithProduction(mold),
              initialStatus: 'RUNNING',
            })
          }
        }}
      />
      <CompleteAndPutawayDrawer
        open={!!completePutawayRun}
        run={completePutawayRun}
        onClose={() => setCompletePutawayRun(undefined)}
      />
      <OperationDrawer open={!!moldOperation} mold={moldOperation?.mold} action={moldOperation?.action} onClose={() => setMoldOperation(undefined)} />
      <ProductionLedgerImportDrawer open={importOpen} onClose={() => setImportOpen(false)} />
    </div>
  )
}
