import { AccountBookOutlined, FileExcelOutlined } from '@ant-design/icons'
import { Alert, Button, Modal, Radio, Space, Spin, Typography } from 'antd'
import { useEffect, useRef, useState } from 'react'
import { matchesBatch, readPrices, submitPrices, type PriceFiles, type PriceResult, type PriceRow } from '../api/settlementPrices'
import { MonthlyCounts, SettlementPriceTable } from './SettlementPriceTable'
import './settlementPrices.css'

const supplies = { UNKNOWN: '待核', NORMAL: '正常', SUPPLEMENT: '补料' }

function fileError({ files, scope }: PriceFiles) {
  if (files.length > 12) return '一次最多选择 12 份月表。'
  if (files.some(file => !/\.xlsx?$/i.test(file.name))) return '月表只支持 .xls 或 .xlsx。'
  if (scope && !/\.json$/i.test(scope.name)) return '核准范围请选择 JSON 文件。'
  if (files.reduce((sum, file) => sum + file.size, scope?.size ?? 0) > 24 * 1024 * 1024)
    return '文件合计不能超过 24 MB，请分批导入。'
}

function History({ productId }: { productId?: number }) {
  const [rows, setRows] = useState<PriceRow[]>()
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    readPrices({ product_id: productId }, controller.signal)
      .then(data => { if (!controller.signal.aborted) setRows(data.rows) })
      .catch(() => { if (!controller.signal.aborted) setError('参考价读取失败，请重新打开并检查登录权限。') })
    return () => controller.abort()
  }, [productId])
  if (error) return <Alert type="error" title={error} />
  return rows ? <SettlementPriceTable rows={rows} history /> : <Spin />
}

function ImportStatements({ close, back }: { close: () => void, back: () => void }) {
  const [input, setInput] = useState<PriceFiles>({ files: [], supply: 'UNKNOWN' })
  const [result, setResult] = useState<PriceResult>()
  const [expected, setExpected] = useState<PriceRow[]>([])
  const [confirm, setConfirm] = useState(false)
  const [verified, setVerified] = useState(false)
  const [busy, setBusy] = useState<'preview' | 'save' | 'verify'>()
  const [error, setError] = useState('')
  const running = useRef<AbortController | null>(null)
  useEffect(() => () => running.current?.abort(), [])
  const { files, scope, supply } = input
  const counts = result?.counts
  const saved = !!result?.batch_id
  const warning = fileError(input)

  function change(next: PriceFiles) {
    setInput(next)
    setResult(undefined)
    setError('')
    setConfirm(false)
  }

  async function run(action: 'preview' | 'save' | 'verify') {
    if (running.current || warning || !files.length) return
    if (action === 'save' && (!result?.token || !result.counts.eligible || !confirm)) return
    const controller = new AbortController()
    running.current = controller
    const timeout = window.setTimeout(() => controller.abort(), 120000)
    setBusy(action)
    setError('')
    setVerified(false)
    try {
      if (action === 'verify' && result?.batch_id) {
        const { rows } = await readPrices({ batch_id: result.batch_id }, controller.signal)
        if (matchesBatch(expected, rows, result.batch_id) && result.created === expected.length) setVerified(true)
        else setError('本批读回结果和预览不一致，请核查历史记录，勿重复提交。')
      } else if (action !== 'verify') {
        const response = await submitPrices(input, controller.signal, action === 'save' ? result?.token : undefined)
        if (action === 'preview') {
          if (response.scoped !== !!scope) throw new Error('核准范围校验失败，请重新选择文件。')
          setExpected(response.rows.filter(row => row.status === 'NEW' || row.status === 'CHANGED'))
        }
        setResult(response)
      }
    } catch (e) {
      if (e && typeof e === 'object' && 'status' in e && [401, 403].includes(Number(e.status))) {
        close()
        return
      }
      const detail = e instanceof Error && !controller.signal.aborted ? e.message : '连接超时，请检查网络。'
      if (action !== 'verify') setResult(undefined)
      setError(action === 'save' ? '未取得保存回执，请先查看历史记录再重新预览。' + detail : detail)
    } finally {
      window.clearTimeout(timeout)
      running.current = null
      setBusy(undefined)
      setConfirm(false)
    }
  }

  return <>
    <div className="price-actions">
      <Button onClick={back} disabled={!!busy}>返回历史记录</Button>
      {!saved && <Typography.Text type="secondary">可多选或分次添加原始月表，每次最多 12 份，合计不超过 24 MB。</Typography.Text>}
    </div>
    {!saved && <fieldset className="price-upload" disabled={!!busy}>
      <label>翔邦结算明细（.xls / .xlsx）
        <input type="file" multiple accept=".xls,.xlsx" aria-label="选择翔邦月表" onChange={event => {
          const added = Array.from(event.target.files ?? [])
          if (added.length) change({ ...input, files: files.concat(added) })
          event.target.value = ''
        }} />
      </label>
      <label>核准范围（选填）
        <input type="file" accept=".json" aria-label="选择核准范围" onChange={event => {
          const selected = event.target.files?.[0]
          if (selected) change({ ...input, scope: selected, supply: 'UNKNOWN' })
          event.target.value = ''
        }} />
      </label>
      <div className="price-file-list">
        {files.map((file, index) => <div key={index}>
          {file.name}
          <Button size="small" type="link" disabled={!!busy}
            onClick={() => change({ ...input, files: files.filter((_, i) => index !== i) })}>移除</Button>
        </div>)}
        {scope && <div>已选核准范围 · {scope.name}
          <Button size="small" type="link" disabled={!!busy}
            onClick={() => change({ ...input, scope: undefined })}>移除核准范围</Button>
        </div>}
      </div>
      <div className="price-actions">
        <div>
          整批供料性质
          <Radio.Group value={supply} disabled={!!busy || !!scope} onChange={event => change({ ...input, supply: event.target.value })}
            options={Object.entries(supplies).map(([value, label]) => ({ value, label }))} />
          <div>{scope ? '使用核准包时只导入包内记录，供料统一待核。' : '未区分正常和补料时请保留待核，已确认同一性质才能整批指定。'}</div>
        </div>
        <Button type={result ? 'default' : 'primary'} disabled={!files.length || !!warning || !!busy} loading={busy === 'preview'}
          onClick={() => run('preview')}>{result ? '重新预览' : '预览月表'}</Button>
      </div>
    </fieldset>}
    {(warning || error) && <Alert type="error" showIcon title={warning || error} />}
    {result && counts && <>
      <div className="price-actions">
        <div>
          <strong>{result.scoped ? '核准范围已匹配' : '未附核准包'} · 供料{supplies[supply]} · {counts.products} 个产品</strong>
          <div>原表 {counts.lines} 行 · 新价 {counts.new} 条 · 变价 {counts.changed} 条 · 重复 {counts.duplicate} 条 · 隔离 {counts.conflict} 条</div>
        </div>
        {saved ? <Button onClick={() => run('verify')} loading={busy === 'verify'}>复核本批</Button> :
          <Button type="primary" disabled={!result.token || !counts.eligible || !!busy} onClick={() => setConfirm(true)}>
            核对导入 {counts.eligible} 条
          </Button>}
      </div>
      <MonthlyCounts rows={result.rows} />
      {saved && <Alert showIcon type={verified ? 'success' : 'info'} title={verified ?
        `批次 #${result.batch_id} 已重新读回，${expected.length} 条与预览逐条一致。` :
        `批次 #${result.batch_id} 新增 ${result.created} 条，服务端已核对 ${result.verified} 条。`} />}
      <SettlementPriceTable key={result.batch_id ?? result.token} rows={result.rows} />
      {confirm && <Modal open title="确认写入结算参考价" okText={`确认写入 ${counts.eligible} 条`}
        cancelText="返回核对" confirmLoading={busy === 'save'} cancelButtonProps={{ disabled: !!busy }}
        onCancel={() => { if (!busy) setConfirm(false) }} onOk={() => run('save')}>
        <p>翔邦 · {result.scoped ? '限核准范围' : '未附核准包'} · 供料{supplies[supply]} · {counts.products} 个产品</p>
        <MonthlyCounts rows={result.rows} />
        <p>将保存全部可写行，表格筛选只帮助查看。跳过重复和隔离项，不改历史出退货或财务。</p>
      </Modal>}
    </>}
  </>
}

export function SettlementPrices({ productId }: { productId?: number }) {
  const [mode, setMode] = useState<'history' | 'import'>()
  const close = () => setMode(undefined)
  return <>
    <Button icon={<AccountBookOutlined />} onClick={() => setMode('history')}>
      {productId ? '本产品结算参考价' : '结算参考价'}
    </Button>
    {mode && <Modal open width={1080} footer={null} onCancel={close} mask={{ closable: false }}
      title={mode === 'import' ? '导入翔邦月表' : `结算参考价 · ${productId ? '档案 #' + productId : '全部产品'}`}>
      <div className="settlement-prices">
        <Space wrap>
          {mode === 'history' && !productId && <Button type="primary" icon={<FileExcelOutlined />} onClick={() => setMode('import')}>导入翔邦月表</Button>}
          <Typography.Text>税前元/件，仅供管理者参考。月价不代表约定价、收款或订单结算。</Typography.Text>
        </Space>
        <Typography.Text type="secondary">客户列账件数、厂内称重估算件数、流程卡标准数和退货核减后净交付分别记录。单重、袋筐皮重都可能造成差异，请先核实。</Typography.Text>
        {mode === 'history' ? <History productId={productId} /> : <ImportStatements close={close} back={() => setMode('history')} />}
      </div>
    </Modal>}
  </>
}
