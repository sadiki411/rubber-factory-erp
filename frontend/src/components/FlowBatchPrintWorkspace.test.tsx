import { App } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { FlowBatchPrintWorkspace } from './FlowBatchPrintWorkspace'
import { flowApi, type FlowPrintPlan, type PrintJob } from '../flowcards'

vi.mock('../flowPrintWindow', async original => ({
  ...await original<typeof import('../flowPrintWindow')>(), withFlowPrintWindow: (task:()=>Promise<unknown>)=>task(),
}))
vi.mock('../flowcards', async original => ({
  ...await original<typeof import('../flowcards')>(),
  flowApi:{ printOrderOptions:vi.fn(), printOrderPlan:vi.fn(), print:vi.fn(), printResult:vi.fn(), printJob:vi.fn(), printPreview:vi.fn() },
}))
globalThis.ResizeObserver=class {observe(){} unobserve(){} disconnect(){}}
Object.defineProperty(window,'matchMedia',{writable:true,value:(media:string)=>({matches:false,media,addListener:vi.fn(),removeListener:vi.fn(),addEventListener:vi.fn(),removeEventListener:vi.fn()})})
const selected = [{id:1, order_no:'SYNTH-A', item_no:'01', customer:'合成客户', status:'进行中', has_cards:true},
  {id:2, order_no:'SYNTH-B', item_no:'02', customer:'合成客户', status:'进行中', has_cards:true}]
const cards = selected.map((order,index)=>({id:'card-'+order.id,card_no:'FC-SYNTH-'+order.id,sequence:1,denominator:1,group_id:'group-'+index,reprint:false,orders:[order]}))
const plan:FlowPrintPlan = {packets:[cards],card_count:2,write_enabled:true,pending_jobs:[],counts:{pending:0,reprint:0,identity_mismatch:0,first_print:2}}
const job:PrintJob = {id:'test-job',status:'PENDING',request_key:'synthetic',pdf_url:'/print.pdf',file_prepared:true,pdf_sha256:'test',paper_layout:'A5_SINGLE',
  items:cards.map(c=>({card_id:c.id,card_no:c.card_no,group_id:c.group_id,sequence:1,denominator:1,status:'UNKNOWN',active:true,proposed_reprint:0,
    order_refs:c.orders.map(o=>o.order_no+'/'+o.item_no)}))}

beforeEach(() => vi.clearAllMocks())

it('selects explicit items and sends only existing selected card ids with A5',async()=>{
  vi.mocked(flowApi.printOrderOptions).mockResolvedValue({count:2,results:selected})
  vi.mocked(flowApi.printOrderPlan).mockResolvedValue(plan)
  vi.mocked(flowApi.print).mockResolvedValue(job)
  render(<QueryClientProvider client={new QueryClient()}><App><FlowBatchPrintWorkspace specification="SYNTH-DN125" material="SYNTH-E6514" readOnly={false}/></App></QueryClientProvider>)
  expect(await screen.findByRole('checkbox',{name:/SYNTH-A/})).not.toBeChecked()
  fireEvent.click(screen.getByRole('button',{name:'全选本页已有卡的订单'}))
  fireEvent.click(screen.getByRole('button',{name:'汇总所选订单的卡'}))
  expect(await screen.findByText('本册已选 2 张')).toBeInTheDocument()
  const scope={specification:'SYNTH-DN125',material:'SYNTH-E6514',order_ids:[1,2]}
  expect(flowApi.printOrderPlan).toHaveBeenCalledWith({order_scope:scope,paper_layout:'A5_SINGLE',include_reprints:false})
  expect(flowApi.print).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{name:'打印本册所选原卡'}))
  await waitFor(()=>expect(flowApi.print).toHaveBeenCalledWith(expect.objectContaining({card_ids:['card-1','card-2'],order_scope:scope,paper_layout:'A5_SINGLE',include_reprints:false})))
  expect(await screen.findByText(/A5 横向，实际大小 100%/)).toBeInTheDocument()
  expect(screen.getByRole('checkbox',{name:/SYNTH-A\/01 · 第 1\/1 批/})).toBeInTheDocument()
  expect(flowApi.printResult).not.toHaveBeenCalled()
})

it('passes orders without cards to planning instead of sending them to print',async()=>{
  const onPrepare=vi.fn()
  vi.mocked(flowApi.printOrderOptions).mockResolvedValue({count:2,results:selected.map((row,i)=>({...row,
    has_cards:false,order_status:'OPEN',order_quantity:100+i}))})
  render(<QueryClientProvider client={new QueryClient()}><App><FlowBatchPrintWorkspace specification="SYNTH-DN125" material="SYNTH-E6514" readOnly={false} onPrepare={onPrepare}/></App></QueryClientProvider>)
  const links = await screen.findAllByRole('link',{name:'没有可用原卡 · 单项次制卡'})
  expect(links).toHaveLength(2)
  expect(links[0]).toHaveAttribute('href', expect.stringContaining('/flow-cards?order_id=1&order_plan=1'))
  expect(screen.getByRole('checkbox',{name:/SYNTH-A/})).toBeDisabled()
  fireEvent.click(screen.getByRole('button',{name:'去多单制卡 / 试算'}))
  expect(screen.getByRole('checkbox',{name:/SYNTH-A/})).not.toBeChecked()
  fireEvent.click(await screen.findByRole('button',{name:'全选本页进行中订单'}))
  expect(screen.getByText('订购件数合计 201 件')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'带入所选订单'}))
  expect(onPrepare).toHaveBeenCalledWith([1,2])
  expect(flowApi.printOrderPlan).not.toHaveBeenCalled()
})

it('keeps filters and eligible selected orders when switching in either direction', async () => {
  const orders = [
    {...selected[0], order_status: 'OPEN', order_quantity: 100},
    {...selected[1], order_status: 'COMPLETED', order_quantity: 150},
    {...selected[0], id: 3, order_no: 'SYNTH-C', order_status: 'OPEN', order_quantity: 200, has_cards: false},
  ]
  vi.mocked(flowApi.printOrderOptions).mockResolvedValue({count: 3, results: orders})
  vi.mocked(flowApi.printOrderPlan).mockResolvedValue(plan)
  const onPrepare = vi.fn()
  render(<QueryClientProvider client={new QueryClient()}><App><FlowBatchPrintWorkspace specification="SYNTH-DN125" material="SYNTH-E6514" readOnly={false} onPrepare={onPrepare}/></App></QueryClientProvider>)

  await screen.findByRole('checkbox',{name:/SYNTH-A/})
  fireEvent.change(screen.getByLabelText('筛订单号／项次（可空）'),{target:{value:'SYNTH'}})
  fireEvent.click(screen.getByRole('button',{name:'查订单'}))
  await waitFor(() => expect(vi.mocked(flowApi.printOrderOptions).mock.calls.some(([filters]) => filters.get('q') === 'SYNTH')).toBe(true))
  fireEvent.click(await screen.findByRole('checkbox',{name:/SYNTH-A/}))
  fireEvent.click(screen.getByRole('checkbox',{name:/SYNTH-B/}))
  fireEvent.click(screen.getByRole('button',{name:'汇总所选订单的卡'}))
  expect(await screen.findByText('本册已选 2 张')).toBeInTheDocument()

  fireEvent.click(screen.getByRole('button',{name:'去多单制卡 / 试算'}))
  expect(screen.getByLabelText('规格')).toHaveValue('SYNTH-DN125')
  expect(screen.getByLabelText('材质')).toHaveValue('SYNTH-E6514')
  expect(screen.getByLabelText('筛订单号／项次（可空）')).toHaveValue('SYNTH')
  expect(screen.getByRole('checkbox',{name:/SYNTH-A/})).toBeChecked()
  expect(screen.getByRole('checkbox',{name:/SYNTH-B/})).not.toBeChecked()
  expect(screen.getByRole('checkbox',{name:/SYNTH-B/})).toBeDisabled()
  expect(screen.getByRole('checkbox',{name:/SYNTH-C/})).not.toBeChecked()
  fireEvent.click(screen.getByRole('checkbox',{name:/SYNTH-C/}))
  fireEvent.click(screen.getByRole('button',{name:'带入所选订单'}))
  expect(onPrepare).toHaveBeenCalledWith([1,3])

  fireEvent.click(screen.getByRole('radio',{name:'批量打印已有卡'}))
  expect(screen.getByRole('checkbox',{name:/SYNTH-A/})).toBeChecked()
  expect(screen.getByRole('checkbox',{name:/SYNTH-C/})).not.toBeChecked()
  expect(screen.getByRole('checkbox',{name:/SYNTH-C/})).toBeDisabled()
  expect(screen.queryByText('本册已选 2 张')).not.toBeInTheDocument()
  expect(screen.queryByRole('button',{name:'打印本册所选原卡'})).not.toBeInTheDocument()
  expect(flowApi.print).not.toHaveBeenCalled()
})

it('keeps the pending print task available and prevents mode switches during its loading and result review', async () => {
  vi.mocked(flowApi.printOrderOptions).mockResolvedValue({count:2, results:selected})
  vi.mocked(flowApi.printOrderPlan).mockResolvedValue({
    ...plan, card_count: 0, packets: [], counts: {...plan.counts, pending: 2, first_print: 0},
    pending_jobs: [{id: job.id, card_ids: cards.map(card => card.id)}],
  })
  let resolveJob: (value: PrintJob) => void = () => undefined
  vi.mocked(flowApi.printJob).mockReturnValue(new Promise(resolve => { resolveJob = resolve }))
  const onPrepare = vi.fn()
  render(<QueryClientProvider client={new QueryClient()}><App><FlowBatchPrintWorkspace specification="SYNTH-DN125" material="SYNTH-E6514" readOnly={false} onPrepare={onPrepare}/></App></QueryClientProvider>)

  fireEvent.click(await screen.findByRole('checkbox',{name:/SYNTH-A/}))
  fireEvent.click(screen.getByRole('button',{name:'汇总所选订单的卡'}))
  fireEvent.click(await screen.findByRole('button',{name:/原任务 test-job/}))
  expect(screen.getByRole('radio',{name:'多单制卡 / 试算'})).toBeDisabled()
  expect(screen.getByRole('button',{name:'去多单制卡 / 试算'})).toBeDisabled()
  resolveJob(job)

  expect(await screen.findByText('尚未确认出纸')).toBeInTheDocument()
  expect(screen.getByRole('button',{name:'去多单制卡 / 试算', hidden:true})).toBeDisabled()
  expect(screen.getByRole('link',{name:'下载原 PDF'})).toHaveAttribute('href','/print.pdf')
  fireEvent.click(screen.getByRole('button',{name:'关闭（不登记结果）'}))
  expect(await screen.findByRole('button',{name:/原任务 test-job/})).toBeEnabled()
  expect(flowApi.printJob).toHaveBeenCalledWith(job.id)
  expect(flowApi.print).not.toHaveBeenCalled()
  expect(flowApi.printResult).not.toHaveBeenCalled()
  expect(onPrepare).not.toHaveBeenCalled()
})

it('blocks order preparation entry points for a read-only account even with initial prepare mode requested',async()=>{
  vi.mocked(flowApi.printOrderOptions).mockResolvedValue({count:1, results:[{...selected[0],has_cards:false,order_status:'OPEN'}]})
  const onPrepare = vi.fn()
  render(<QueryClientProvider client={new QueryClient()}><App><FlowBatchPrintWorkspace specification="SYNTH-DN125" material="SYNTH-E6514" readOnly initialPrepare onPrepare={onPrepare}/></App></QueryClientProvider>)
  expect(await screen.findByRole('checkbox',{name:/SYNTH-A/})).toBeDisabled()
  expect(screen.queryByRole('radio',{name:'多单制卡 / 试算'})).not.toBeInTheDocument()
  expect(screen.queryByRole('button',{name:'去多单制卡 / 试算'})).not.toBeInTheDocument()
  expect(screen.queryByRole('link',{name:'没有可用原卡 · 单项次制卡'})).not.toBeInTheDocument()
  expect(screen.getByRole('button',{name:'汇总所选订单的卡'})).toBeDisabled()
  expect(onPrepare).not.toHaveBeenCalled()
})
