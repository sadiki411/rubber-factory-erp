import { Alert, Button, Card, Checkbox, Descriptions, Form, Input, InputNumber, Pagination, Select, Space, Table, Tag, Typography } from 'antd'
import { lazy, Suspense, useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useReadOnly } from '../access'
import { flowApi, flowLimitText, flowRequestKey, finishFlowRequest, estimateOrderMolds, recordedCavities, splitPlannedMolds, DEFAULT_PAPER_LAYOUT, MAX_PLANNED_MOLDS, MAX_MOLDS_PER_CARD, MAX_CARDS_PER_PLAN, type PaperLayout, type PreparationContext, type PreparationGroup, type PreparationSource, type PreparationStandard, type FlowGroup, type PrintJob, type PlanPreview, type FlowCard } from '../flowcards'
import { inspectionItemLabel } from '../inspectionItemLabel'
import { ProductStandardEditor as StandardEditor } from './ProductStandardEditor'
import { PreparationGuidancePanel } from './PreparationGuidancePanel'
import { FlowPrintLayout, FlowPrintPreview } from './FlowPrintLayout'
import { FlowAppearancePicker } from './FlowAppearancePicker'
import { OptionalPaperInspection } from './OptionalPaperInspection'
import { OrderCustomerInspectionPanel } from './CustomerInspectionPanel'
import { customerInspectionApi, type CustomerInspection } from '../customerInspection'
import { FlowVoidDialog } from './FlowPrintResults'
import { productSpecificationApi } from '../api/client'
import type { FlowPrintWindow } from '../flowPrintWindow'

const ProductSpecificationDrawer = lazy(() => import('./ProductSpecificationDrawer').then(module=>({default:module.ProductSpecificationDrawer})))
const STATE = { LEGACY: '旧记录·待复核适用性', DRAFT: '草稿', ACTIVE: '生效', SUPERSEDED: '已被替代' }
const PARAMETERS = [
  ['primary_curing_time', '一次加硫时间'], ['pressure', '压力（来源注明类别）'], ['venting', '排气'],
  ['arrangement', '排列/排料'], ['release_agent', '离型剂'], ['machine_type', '机型/吨位'], ['oil', '毛边洒油'], ['experience', '异常经验'],
]
const NUMERIC_PARAMETERS = new Set(['primary_curing_time','pressure'])
const WEIGHT_SOURCE:Record<string,string> = { RUN:'生产段条重',PRODUCT_ACTUAL:'产品资料的实际料重',PRODUCT_STRIPS:'产品资料的条重',MISSING:'未登记' }
const PAPER_WEIGHT = /^\s*[0-9]{1,9}(?:\.[0-9]{1,2})?\s*(?:g|克)?(?:\s*[/／]\s*[0-9]{1,9}(?:\.[0-9]{1,2})?\s*(?:g|克)?)?\s*$/i
const sourceText = (c: PreparationSource) => `${c.order_id ? `订单项#${c.order_id}` : '产品通用'} · ${c.source_file || '人工资料'} · ${c.source_sheet || '未登记表'} ${c.source_row == null ? '' : `第${c.source_row}行`} · ${c.version || '原版号未登记'}`
const sourceLink = (c: PreparationSource) => c.source_url ? <a href={c.source_url} target="_blank" rel="noopener noreferrer">{sourceText(c)} · 查看原件</a> : sourceText(c)


export function FlowPreparationWorkspace({ data, refresh, lookup, settings, printResults, print, openPrint, beginPrint }: { data: PreparationContext; refresh: () => void; lookup: ReactNode; settings: ReactNode; printResults: ReactNode; print: (ids: string[], secondInspection: boolean, paperLayout: PaperLayout) => Promise<PrintJob | void>; openPrint?: (id: string, cardId?: string, groupId?: string)=>Promise<void>; beginPrint?: () => FlowPrintWindow | undefined }) {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const readOnly = useReadOnly()
  const queryClient = useQueryClient()
  const [form] = Form.useForm()
  const [group,setGroup] = useState<PreparationGroup | null>(null)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const [editor,setEditor] = useState(false)
  const [addingAppearance,setAddingAppearance] = useState(false)
  const [productEditor,setProductEditor] = useState(false)
  const productDetail = useQuery({queryKey:['flow-product-specification',data.product.id],
    queryFn:()=>productSpecificationApi.detail(data.product.id),enabled:productEditor})
  const [adopt,setAdopt] = useState<CustomerInspection>()
  const [dismissedAdopt,setDismissedAdopt] = useState(false)
  const [activated,setActivated] = useState<PreparationStandard>()
  const [preview,setPreview] = useState<PlanPreview>()
  const [samples,setSamples] = useState<Record<string,string>>({})
  const [secondInspection,setSecondInspection] = useState(false)
  const [paperLayout, setPaperLayout] = useState<PaperLayout>(DEFAULT_PAPER_LAYOUT)
  const sampleUrls=useRef<Record<string,string>>({})
  const clearSamples=useCallback(()=>{Object.values(sampleUrls.current).forEach(url=>URL.revokeObjectURL(url));sampleUrls.current={};setSamples({})},[])
  useEffect(()=>()=>{Object.values(sampleUrls.current).forEach(url=>URL.revokeObjectURL(url))},[])
  const [cardPage,setCardPage] = useState(1)
  const [printPage,setPrintPage] = useState(1)
  const [voiding,setVoiding] = useState<FlowCard[]>()
  const init = useRef('')
  const paperItemsPicked = useRef(false)
  const paperInspectionOptions = data.paper_inspection_options || []
  const contextKey = `${data.product.id}:${data.run_id}:${data.order_ids.join(',')}`
  const directBatch = !data.run_id && data.order_ids.length>1
  const orderPlanning = !data.run_id && (data.batch_order_quantity ?? 0) > 0
  const productTotal = recordedCavities(data.raw_process_reference?.total_cavities)
  const productEffective = recordedCavities(data.raw_process_reference?.effective_cavities)
  const cavityMismatch = productTotal !== undefined && productEffective !== undefined && productEffective > productTotal
  const defaultEffective = cavityMismatch ? undefined : productEffective
  const onlyTotalRecorded = productTotal !== undefined && !data.raw_process_reference?.effective_cavities?.trim()
  const hasIssued = group?.status==='GENERATED'||group?.status==='VOID'
  const cards = useQuery({queryKey:['prepared-cards',group?.id,group?.status,cardPage],queryFn:() => flowApi.cards(group!.id,cardPage),enabled:hasIssued})
  const pendingPrints = useQuery({queryKey:['flow-pending-prints',group?.id,printPage],queryFn:() => flowApi.pendingPrints(group!.id,printPage),enabled:group?.status==='GENERATED'&&Boolean(openPrint)})
  const availableCards = (cards.data?.results || []).filter(c=>c.status==='ACTIVE'&&!c.pending_print_job_id)
  const initialCards = availableCards.filter(c=>!c.printed_at)
  const printedCards = availableCards.filter(c=>Boolean(c.printed_at))
  const disabled = readOnly || !data.write_enabled
  const canEdit=!disabled&&data.can_maintain_standard
  const preparationBlocked = Boolean(data.batch_preparation_block)
  const batchSource = directBatch ? data.orders.find(order=>order.id===data.batch_inspection_order_id) : undefined
  const batchAdoptionKey = batchSource ? data.batch_inspection_adoption_key : undefined
  const allowBatchAdoption = Boolean(canEdit && !hasIssued && !preparationBlocked && batchSource && batchAdoptionKey)
  const openFromUrl=canEdit&&data.order_ids.length===1&&params.get('adopt_standard')==='1'&&!dismissedAdopt
  const orderInspection=useQuery({queryKey:['customer-inspection',data.order_ids[0]],queryFn:()=>customerInspectionApi.get(data.order_ids[0]),enabled:openFromUrl})
  const urlInspection=orderInspection.data?.inspection
  const currentAdoption = adopt && (!directBatch || (allowBatchAdoption && adopt.order_id===batchSource?.id && adopt.adoption_key===batchAdoptionKey)) ? adopt : undefined
  const adopting=currentAdoption||(openFromUrl&&urlInspection&&['CONFIRMED','INHERITED'].includes(urlInspection.status)&&urlInspection.adoption_key?urlInspection:undefined)
  const standards=activated&&!data.standards.some(s=>s.id===activated.id)?[activated,...data.standards]:data.standards
  const applyGroup = useCallback((g: PreparationGroup | null) => {
    setGroup(g); setCardPage(1); setPrintPage(1); setError(''); setPreview(undefined); clearSamples()
    const s = data.standards.find((s) => s.id === (g?.snapshot.standard?.id || data.auto_standard_id))
    form.resetFields()
    const snapshot = g?.snapshot as (FlowGroup['snapshot'] & {decisions?: Record<string,number>;preparation_notes?:string;arrangement?:Record<string,unknown>}) | undefined
    const isSuggestion=!data.run_id&&['ARRANGEMENT_SUGGESTION','BATCH_ESTIMATE'].includes(g?.snapshot.plan_source||'')
    const planned = isSuggestion ? null : g?.planned_molds ?? data.suggested_molds
    const perCard = g?.molds_per_card ?? s?.snapshot.packaging?.molds_per_card ?? 100
    form.setFieldsValue({planned_molds:planned,card_molds:isSuggestion?[]:g?.snapshot.card_molds || splitPlannedMolds(planned,perCard),range_start:g?.range_start ?? data.available_ranges[0]?.[0],molds_per_card:perCard,standard_id:s?.id,whole_mold:g?.whole_mold&&g.whole_mold!=='UNKNOWN'?g.whole_mold:s?.whole_mold||'UNKNOWN',diagram_id:g?.snapshot.diagram_id,decisions:snapshot?.decisions || {},preparation_notes:snapshot?.preparation_notes,append_confirmed:snapshot?.append_confirmed===true,process_adjustments:Object.entries(g?.snapshot.process_overrides||{}).map(([name,value])=>({name,...value})),...snapshot?.arrangement})
    if(orderPlanning) form.setFieldsValue({
      batch_effective_cavities:snapshot?.batch_estimate?.effective_cavities ?? defaultEffective,
      batch_defect_rate:snapshot?.batch_estimate ? Number(snapshot.batch_estimate.defect_rate) : undefined,
    })
    const saved = snapshot?.paper_material
    const defaults = data.paper_material_defaults
    form.setFieldsValue({paper_material: {
      actual_material_length: saved?.actual_material_length ?? defaults?.actual_material_length ?? '',
      weight_g: saved?.weight_g ?? defaults?.weight_g ?? '',
    }})
    form.setFieldValue('temperature_plan',g?.snapshot.temperature_plan||s?.snapshot.packaging?.temperature_plan||{mode:'PENDING'})
    form.setFieldValue('appearance_ids', (snapshot?.appearance ?? s?.snapshot.appearance ?? data.appearance.slice(0,4)).map(a=>a.id))
    paperItemsPicked.current = snapshot?.paper_inspection_items !== undefined
    form.setFieldValue('paper_inspection_items', snapshot?.paper_inspection_items ?? s?.snapshot.packaging?.paper_inspection_items ?? [])
  }, [data, form, clearSamples, orderPlanning, defaultEffective])
  useEffect(() => {if(init.current !== contextKey) {init.current=contextKey; queueMicrotask(() => applyGroup(data.preferred_group))}},[contextKey,data,applyGroup])
  const standardId = Form.useWatch('standard_id',form)
  const molds = Form.useWatch('planned_molds',form)
  const per = Form.useWatch('molds_per_card',form)
  const cavities = Form.useWatch<number>('batch_effective_cavities',form)
  const defectRate = Form.useWatch<number>('batch_defect_rate',form)
  const suggested = orderPlanning ? estimateOrderMolds(data.batch_order_quantity, cavities, defectRate) : undefined
  const suggestedCards = splitPlannedMolds(suggested, per)
  const allocation: Array<number | null> = Form.useWatch('card_molds',form) || []
  const total = allocation.reduce<number>((sum,value)=>sum+(Number(value)||0),0)
  const validPlan = Number.isInteger(per) && per >= 1 && per <= MAX_MOLDS_PER_CARD
    && allocation.length > 0 && allocation.length <= MAX_CARDS_PER_PLAN
    && allocation.every(v=>Number.isInteger(v) && Number(v) > 0 && Number(v) <= MAX_MOLDS_PER_CARD)
    && total <= MAX_PLANNED_MOLDS && total === molds
  const standard = standards.find((s) => s.id === (group?.status==='GENERATED'?group.snapshot.standard?.id:standardId))
  const applyPaperDefaults = (row?: PreparationStandard) => {
    if(!paperItemsPicked.current) form.setFieldValue('paper_inspection_items',row?.snapshot.packaging?.paper_inspection_items || [])
  }
  const adoptActivated=(row:PreparationStandard)=>{
    setActivated(row);setPreview(undefined);clearSamples()
    if(group?.status!=='GENERATED') {
      applyPaperDefaults(row)
      form.setFieldsValue({standard_id:row.id,whole_mold:row.whole_mold,temperature_plan:row.snapshot.packaging?.temperature_plan||{mode:'PENDING'},
        appearance_ids:row.snapshot.appearance?.map(a=>a.id)})
    }
  }
  const selectedContext = useQuery({queryKey:['selected-preparation-standard',contextKey,standardId],queryFn:async()=>{
    const query=new URLSearchParams({product_id:String(data.product.id),standard_id:String(standardId),...(data.run_id?{run_id:String(data.run_id)}:{order_ids:data.order_ids.join(','),order_plan:'1'})})
    return await flowApi.context(query) as PreparationContext
  },enabled:Boolean(standardId&&standardId!==data.auto_standard_id&&group?.status!=='GENERATED')})
  const currentContext=standardId&&standardId!==data.auto_standard_id?selectedContext.data||data:data
  const count = allocation.length || null
  const perform = async (work: () => Promise<void>) => {setBusy(true);setError('');try{await work()}catch(e){setError(e instanceof Error?e.message:'请核对标出的必填项。')}finally{setBusy(false)}}
  const refreshPrintTasks = () => {
    void queryClient.invalidateQueries({queryKey:['prepared-cards']})
    void queryClient.invalidateQueries({queryKey:['flow-pending-prints']})
  }
  const reprint = (ids:string[]) => perform(async()=>{
    const popup = beginPrint?.()
    try {const job=await print(ids, secondInspection, paperLayout);if(job)popup?.show(job);else popup?.close()}
    catch(error){popup?.close();throw error}
    finally {refreshPrintTasks()}
  })
  const voidChanged = async () => {
    try { if(group) setGroup(await flowApi.group(group.id) as PreparationGroup) }
    catch (e) {setError((e as Error).message)}
    finally {refresh();void cards.refetch();void pendingPrints.refetch()}
  }
  const payload = async () => {
    const values=await form.validateFields()
    if(values.planned_molds && !validPlan) throw new Error('请核对逐卡模数：每张为正整数，合计必须等于本次预计生产模数。')
    const rows: Array<{name:string}&Record<string,unknown>>=values.process_adjustments||[]
    if(new Set(rows.map((r)=>r.name)).size!==rows.length) throw new Error('本次工艺调整同一参数只能填写一项')
    const {process_adjustments:_,appearance_ids:appearanceIds,batch_effective_cavities:estimateCavities,batch_defect_rate:estimateRate,...rest}=values
    void _
    const estimating = orderPlanning && estimateRate != null
    if (estimating && estimateOrderMolds(data.batch_order_quantity, estimateCavities, estimateRate) === undefined) {
      throw new Error('试算需填写正整数有效孔和 0–100% 的不良率，不良率最多两位小数。清空不良率可直接填预计模数。')
    }
    const estimateFields = estimating ? {batch_effective_cavities:estimateCavities,batch_defect_rate:estimateRate} : {}
    const standardAppearance=standard?.snapshot.appearance?.map(a=>a.id)
    const customAppearance=Array.isArray(appearanceIds)&&JSON.stringify(appearanceIds)!==JSON.stringify(standardAppearance)
    return {...rest,...estimateFields,...(customAppearance?{appearance_ids:appearanceIds}:{}),temperature_plan:form.getFieldValue('temperature_plan'),card_molds:values.planned_molds?values.card_molds:undefined,order_plan:!data.run_id,process_overrides:Object.fromEntries(rows.map(({name,...value})=>[name,value])),product_id:data.product.id,order_id:data.order_ids[0],run_id:data.run_id,order_ids:data.order_ids,...(group?.status==='DRAFT'?{group_id:group.id,expected_revision:group.revision}:{})}
  }
  const save = (generate:boolean) => perform(async () => {
    const popup = generate ? beginPrint?.() : undefined
    try {
      const body = await payload(); const slot=`preparation:${contextKey}:${group?.id||'new'}`
      let result = await flowApi.create({...body,request_key:flowRequestKey(slot,body)}) as PreparationGroup
      setGroup(result); finishFlowRequest(slot)
      if(generate) {
        try { result=await flowApi.generate(result.id,result.revision) as PreparationGroup }
        catch(e) {
          // A lost success response must resolve the same identity before retry.
          const known=await flowApi.group(result.id) as PreparationGroup
          if(known.status!=='GENERATED') throw e
          result=known
        }
      }
      applyGroup(result); refresh()
      if(generate) {
        const firstPage=await flowApi.cards(result.id)
        const job=firstPage.results.length?await print(firstPage.results.map(c=>c.id), secondInspection, paperLayout):undefined
        if(job)popup?.show(job);else popup?.close()
      }
    } catch(error){popup?.close();throw error}
    finally {if(generate)refreshPrintTasks()}
  })
  const active = data.runs.filter((r)=>!r.historical)
  return <>
    <Card title={`${data.product.specification} / ${data.product.material} · 制卡准备`} extra={<Button onClick={refresh}>刷新服务器资料</Button>}>
      <Typography.Paragraph>{data.orders.map((o)=>`${o.order_no}/${o.item_no||'-'}${o.customer_code ? `（客户 ${o.customer_code}）` : ''}`).join('、')} · M=模；制卡不报产量、不动库存或交付</Typography.Paragraph>
      {!hasIssued&&<Button type="primary" ghost style={{marginBottom:12}} onClick={()=>document.getElementById('flow-paper-material')?.scrollIntoView({block:'start'})}>{disabled?'查看本次料长 / 料重':'填写本次料长 / 料重'}</Button>}
      <PreparationGuidancePanel data={currentContext} group={group} standardId={standardId} onEdit={()=>setEditor(true)} canEdit={canEdit} />
      {data.batch_preparation_block && <Alert type="warning" showIcon title="暂不能另建本批制卡计划"
        description={data.batch_preparation_block} />}
      {data.orders.length === 1 && data.orders[0].customer_code !== undefined && <OrderCustomerInspectionPanel key={data.orders[0].id} orderId={data.orders[0].id} compact allowAdopt={canEdit} onAdopt={setAdopt} />}
      {!hasIssued && batchSource && <>
        <Typography.Paragraph type="secondary">本批共用标准的原表来源为 {batchSource.order_no} / {batchSource.item_no || '—'}。</Typography.Paragraph>
        <OrderCustomerInspectionPanel key={batchSource.id} orderId={batchSource.id} compact allowAdopt={allowBatchAdoption}
          adoptionKey={batchAdoptionKey ?? undefined} adoptLabel="带入本批共用标准" onAdopt={setAdopt} />
      </>}
      <Descriptions title="已带入" column={{xs:1,sm:2}} items={[{key:'run',label:'计划来源',children:data.run_id?`任务#${data.run_id} · 已确认计划${data.runs.find((r)=>r.id===data.run_id)?.planned_molds ?? '见原任务'}模`:'订单直接安排：下方填写预计生产模数即可，不必先建生产任务'}, {key:'standard',label:'采用依据',children:group?.status==='GENERATED'?`原卡 v${group.snapshot.standard?.version||'未登记'} · ${group.snapshot.standard?.source||'依据见原卡'}`:standard?`v${standard.version} · ${standard.source}`:'由负责人核对上方逐项待确认资料'}, {key:'saved',label:'本次准备记录',children:group?`${group.id} · 版本${group.revision} · ${group.updated_at} · 经手人#${group.updated_by||'未记录'}`:'尚未保存（查看不会自动创建）'}]} />
      {group?.status!=='GENERATED'&&currentContext.missing.filter(s=>!s.startsWith('唯一适用的生效标准')).map(s=><Alert key={s} type="warning" title={s} />)}
      {selectedContext.isError && <Alert type="error" title="所选版本的来源核对读取失败，不视为没有差异" />}
      {!data.run_id && active.length>1 && <Select style={{width:'100%',marginBlock:12}} placeholder="多个生产段，请明确选择，不自动取最新" options={active.map((r)=>({value:r.id,label:`任务#${r.id} 第${r.segment_no}段 · 机台#${r.station_id||'未定'} · 模具#${r.mold_id||'未定'} · ${r.status_display} · ${r.planned_molds}模`}))} onChange={(id)=>{const next=new URLSearchParams(params);next.set('run_id',String(id));navigate(`?${next}`)}} />}
      {data.runs.some((r)=>r.historical) && <details><summary>历史任务（只追溯，不自动开始新生产）</summary>{data.runs.filter((r)=>r.historical).map((r)=><Typography.Paragraph key={r.id}>任务#{r.id} · {r.status_display} · 原计划{r.planned_molds}模 <Button href={`/production/records/${r.id}`}>查看原任务/卡</Button></Typography.Paragraph>)}<Button href="/production">确有续做：到生产页新增生产段并确认范围</Button></details>}
      <Space wrap style={{marginBlock:12}}>{data.existing_groups.map((g)=>{
        const ids=g.snapshot.orders.map(o=>o.id).sort((a,b)=>a-b)
        const otherDraft=g.status==='DRAFT'&&!data.run_id&&(g.run_id||ids.join(',')!==[...data.order_ids].sort((a,b)=>a-b).join(','))
        const href=otherDraft?'/flow-cards?'+new URLSearchParams(g.run_id?{run_id:String(g.run_id)}:{order_ids:ids.join(','),order_plan:'1'}):undefined
        return <Button key={g.id} href={href} onClick={href?undefined:()=>applyGroup(g)}>{g.status==='GENERATED'?'查看 / 补打原卡':g.status==='VOID'?'查看已作废卡组':otherDraft?'到原订单范围继续准备':'继续上次准备'} {g.id.slice(0,8)} · {g.range_start?`${g.range_start}–${g.range_end}模`:'范围待核'}</Button>
      })}</Space>
      {Object.keys(data.raw_process_reference||{}).length>0 && <details><summary>完整产品参数（只读，条重单位g，不进入库存）</summary><Descriptions column={{xs:1,sm:2}} items={Object.entries(data.raw_process_reference||{}).map(([key,value])=>({key,label:({primary_curing:'一次加硫原文',secondary_curing:'二烤原文',total_cavities:'总孔',effective_cavities:'有效孔',actual_material_length:'实际料长',actual_cut_weight:'实际料重',large_strip_weight_g:'大条条重g',large_strip_count:'大条数量',small_strip_weight_g:'小条条重g',small_strip_count:'小条数量',forming_material_weight_g:'一模排料总重g'} as Record<string,string>)[key]||key,children:value==null||value===''?'未登记':String(value)}))} /></details>}
    </Card>
    {hasIssued&&group?<Card title={`原卡组 ${group.id.slice(0,8)} · ${group.planned_molds}模`}>
      {group.status==='VOID'?<Alert type="warning" title="本组已作废，原卡号仅供追溯" />:<>
        <Alert type="success" title="本组已发号；重复打开查看原卡，不另开首次生产" />
        {openPrint&&<Card size="small" title="待处理打印">
          {pendingPrints.isError?<Alert type="error" title="打印任务读取失败" action={<Button onClick={()=>void pendingPrints.refetch()}>重试</Button>}/>:pendingPrints.isPending?<Typography.Text>正在查找原打印任务…</Typography.Text>:<>
            {!pendingPrints.data?.count&&<Typography.Text>没有待确认打印任务。</Typography.Text>}
            <Space wrap>{pendingPrints.data?.results.map((j,i)=><Button type="primary" key={j.id} onClick={()=>void perform(()=>openPrint(j.id,undefined,group.id))}>处理原打印任务{pendingPrints.data.count>1?` ${(printPage-1)*20+i+1}`:''}</Button>)}</Space>
            {(printPage>1||(pendingPrints.data?.count||0)>20)&&<Pagination current={printPage} total={pendingPrints.data?.count} pageSize={20} showSizeChanger={false} onChange={setPrintPage} />}
          </>}
        </Card>}
        <Space wrap style={{marginBlock:10}}><FlowPrintLayout value={paperLayout} onChange={setPaperLayout} disabled={busy} />
          <Checkbox disabled={busy} checked={secondInspection} onChange={e=>setSecondInspection(e.target.checked)}>本次打印需要二检</Checkbox>
          <FlowPrintPreview ids={availableCards.map(c=>c.id)} layout={paperLayout} second={secondInspection} disabled={readOnly||busy} />
          {!!initialCards.length&&<Button type="primary" disabled={disabled||busy||cards.isError} onClick={()=>void reprint(initialCards.map(c=>c.id))}>首次打印本页（{initialCards.length} 张）</Button>}
          {!!printedCards.length&&<Button disabled={disabled||busy||cards.isError} onClick={()=>void reprint(printedCards.map(c=>c.id))}>补打本页已确认卡（{printedCards.length} 张）</Button>}
          {availableCards.length>1&&<Button danger disabled={disabled||busy||pendingPrints.isError||cards.isError||availableCards.length!==cards.data?.results.length||availableCards.length!==cards.data.count||availableCards.some(c=>c.has_usage)} onClick={()=>setVoiding(availableCards)}>整组作废误发卡</Button>}
        </Space>
      </>}
      {cards.isError?<Alert type="error" title="卡列表读取失败，不视为没有卡" action={<Button onClick={()=>void cards.refetch()}>重试</Button>} />:cards.isPending?<Typography.Paragraph>正在读取原卡与岗位记录…</Typography.Paragraph>:
        <Space direction="vertical" size="small" style={{width:'100%'}}>{cards.data?.results.map(c=><Card key={c.id} size="small" title={`第 ${c.sequence}/${c.denominator} 批 · ${c.planned_molds} 模`}
          extra={<Tag color={c.status==='VOID'?'default':c.pending_print_job_id?'orange':c.printed_at?'green':'blue'}>{c.status==='VOID'?'已作废':c.pending_print_job_id?'打印待确认':c.printed_at?`已打印 · 补打 ${c.reprint_count} 次`:'未确认打印'}</Tag>}>
          <Typography.Paragraph copyable style={{overflowWrap:'anywhere',marginBottom:8}}>{c.card_no}</Typography.Paragraph>
          <Space wrap><Button href={`/flow-cards/cards/${c.id}`}>查看原卡</Button>
            {c.status==='ACTIVE'&&(c.pending_print_job_id&&openPrint?<Button type="primary" disabled={busy} onClick={()=>void perform(()=>openPrint(c.pending_print_job_id!,c.id))}>处理本批待确认打印</Button>:
              <><Button type="primary" disabled={disabled||busy} onClick={()=>void reprint([c.id])}>{c.printed_at?'补打本批':'打印本批'}</Button><Button danger disabled={disabled||busy||Boolean(c.has_usage)} onClick={()=>setVoiding([c])}>{c.has_usage?'已有使用记录':'作废本批'}</Button></>)}
          </Space>
          {!!c.process_todos?.length&&<details><summary>查看本批工序</summary>{c.process_todos.map(t=><div key={t.stage}>{t.label} · {t.notice}{t.employees.length?` · ${t.employees.join('、')}`:''}</div>)}</details>}
        </Card>)}</Space>}
      {(cards.data?.count||0)>100&&<Pagination current={cardPage} total={cards.data?.count} pageSize={100} showSizeChanger={false} onChange={setCardPage} />}
      {(data.available_ranges.length>0 || !data.run_id) && <Button disabled={preparationBlocked} onClick={()=>applyGroup(null)}>{group.status==='VOID'?'重新准备并制卡':data.run_id?'明确追加未覆盖模段':'确有另一批：另建预计生产计划'}</Button>}
      {voiding&&<FlowVoidDialog cards={voiding} close={()=>setVoiding(undefined)} changed={()=>void voidChanged()} />}
    </Card>:<Card title="分卡结果 / 保存本次准备">
      <Form form={form} layout="vertical" onValuesChange={(changed,values)=>{setPreview(undefined);clearSamples();if('paper_inspection_items' in changed) paperItemsPicked.current=true;if('planned_molds' in changed || 'molds_per_card' in changed) form.setFieldValue('card_molds',splitPlannedMolds(values.planned_molds,values.molds_per_card))}}>
      <Card id="flow-paper-material" size="small" title="本次纸卡 · 实际料长与料重" style={{marginBottom:16,scrollMarginTop:70}}>
        <Typography.Paragraph>可直接填写或改本次值，不回写产品资料。留空则纸卡上留空。</Typography.Paragraph>
        {data.paper_material_defaults?.weight_reference && <Alert type="warning" title={`产品资料实际料重原文：${data.paper_material_defaults.weight_reference}`} description="不是可直接带入的克重格式，请核对后填写本次值。" />}
        <div className="flow-form-grid">
          <Form.Item name={['paper_material','actual_material_length']} label="本次实际料长（mm）"><Input disabled={disabled} maxLength={100} placeholder="例如 320" /></Form.Item>
          <Form.Item name={['paper_material','weight_g']} label="本次料重（g）" extra={`有大小条填大条/小条；纸卡不印条数。带入来源：${WEIGHT_SOURCE[data.paper_material_defaults?.weight_source||'MISSING']}。`}
            rules={[{validator:(_, value)=>!value?.trim()||PAPER_WEIGHT.test(value)?Promise.resolve():Promise.reject(new Error('请填单值或大条/小条，例如 13/11，最多两位小数。'))}]}><Input disabled={disabled} maxLength={40} placeholder="例如 13 或 13/11" /></Form.Item>
        </div>
        <Space wrap>
          <Button disabled={disabled} onClick={()=>{const d=data.paper_material_defaults;form.setFieldsValue({paper_material:{actual_material_length:d?.actual_material_length||'',weight_g:d?.weight_g||''}});setPreview(undefined);clearSamples()}}>带入当前参考值</Button>
          <Button disabled={readOnly} onClick={()=>setProductEditor(true)}>编辑产品规格资料</Button>
        </Space>
      </Card>
      {orderPlanning&&<Card size="small" title="按订单件数试算预计模数" style={{marginBottom:16}}>
        <Typography.Paragraph>所选订单订购总量 {data.batch_order_quantity?.toLocaleString()} 件。按订购件数 ×（1 ＋ 预估不良率）÷ 本次有效孔数，向上取整。</Typography.Paragraph>
        <div className="flow-form-grid">
          <Form.Item name="batch_effective_cavities" label="本次有效孔数（孔/模）"
            extra={defaultEffective !== undefined ? `档案有效孔 ${defaultEffective}。请按本次模具核对。` : '请按本次模具填写。'}>
            <InputNumber min={1} max={MAX_MOLDS_PER_CARD} precision={0} disabled={busy} />
          </Form.Item>
          <Form.Item name="batch_defect_rate" label="预估不良率（%）">
            <InputNumber min={0} max={100} precision={2} placeholder="无不良预留填 0" disabled={busy} />
          </Form.Item>
        </div>
        {cavityMismatch && <Alert type="warning" title="档案有效孔超过总孔，请核对本次模具后填写" />}
        {onlyTotalRecorded && <Button disabled={disabled||busy} onClick={()=>{
          form.setFieldValue('batch_effective_cavities',productTotal)
          setPreview(undefined)
          clearSamples()
        }}>确认本次全孔启用（{productTotal} 孔）</Button>}
        {suggested !== undefined && <Alert type={suggestedCards.length ? 'info' : 'warning'} title={`建议 ${suggested.toLocaleString()} 模`}
          description={suggestedCards.length
            ? `按当前每卡模数分 ${suggestedCards.length} 张，尾卡 ${suggestedCards.at(-1)} 模。采用后可逐张调整。`
            : suggested > MAX_PLANNED_MOLDS
              ? '超过单次预计模数上限 10,000,000 模。请按实际批次分别安排。'
              : '请核对每卡模数。一次最多 500 张，每张最多 100,000 模。'}
          action={<Button disabled={disabled||busy||addingAppearance||!suggestedCards.length} onClick={()=>{
            form.setFieldsValue({planned_molds:suggested,card_molds:suggestedCards})
            setPreview(undefined)
            clearSamples()
          }}>采用并分卡</Button>} />}
      </Card>}
      {orderPlanning&&standard?.status!=='ACTIVE'&&<Alert type="warning" title="没有适用的生效标准：可以试算、保存准备，暂不能正式发卡" />}
      <div className="flow-form-grid">
        <Form.Item name="standard_id" label="本次制卡采用的标准"><Select allowClear disabled={addingAppearance} options={standards.filter((s)=>s.status==='ACTIVE'||s.status==='DRAFT').map((s)=>({value:s.id,label:`${s.customer_key||'通用'} v${s.version} · ${STATE[s.status as keyof typeof STATE]} · ${s.source}`}))} onChange={(id)=>{const s=standards.find((s)=>s.id===id);applyPaperDefaults(s);if(s)form.setFieldsValue({whole_mold:s.whole_mold,molds_per_card:s.snapshot.packaging?.molds_per_card||100,card_molds:splitPlannedMolds(molds,s.snapshot.packaging?.molds_per_card||100),temperature_plan:s.snapshot.packaging?.temperature_plan||{mode:'PENDING'},appearance_ids:s.snapshot.appearance?.map(a=>a.id)})}} /></Form.Item>
        {data.run_id && <Form.Item name="range_start" label="本次起始模号"><InputNumber min={1} precision={0} /></Form.Item>}
        <Form.Item name="planned_molds" label="本次预计生产模数"><InputNumber min={1} max={MAX_PLANNED_MOLDS} precision={0} placeholder="例如360模" /></Form.Item>
        <Form.Item name="molds_per_card" label="默认每张卡模数（自动分卡）" rules={[{required:true}]}><InputNumber min={1} max={MAX_MOLDS_PER_CARD} precision={0} /></Form.Item>
        <Form.Item name="diagram_id" label="本副实物模具的定点图（可空）"><Select allowClear options={data.diagrams.map((d)=>({value:d.id,label:`v${d.version} · ${d.direction}`}))} /></Form.Item>
        <Form.Item name="whole_mold" hidden><Input /></Form.Item>
      </div>
      {!!paperInspectionOptions.length&&<Card size="small" title="本次纸卡 · 选印检验项目" style={{marginBottom:16}}>
        <OptionalPaperInspection name="paper_inspection_items" options={paperInspectionOptions} disabled={disabled||busy} />
        <Typography.Text type="secondary">只影响本次纸卡；不改制卡标准默认项。</Typography.Text>
      </Card>}
      {(!standard || standard.snapshot.route?.patrol !== false) && <Card size="small" title="本次纸卡 · 外观检查" style={{marginBottom:16}}>
        <FlowAppearancePicker items={data.appearance} inherited={group?.snapshot.appearance || standard?.snapshot.appearance}
          disabled={disabled||busy} canAdd={canEdit} changed={()=>{setPreview(undefined);clearSamples();refresh()}} saving={setAddingAppearance} />
        <Typography.Text type="secondary">这里只调整本次新卡。以后同一产品也默认使用，请到「详细工艺与检验标准 → 打印项目」保存。</Typography.Text>
      </Card>}
      <Card size="small" title="逐张分配模数（每张及尾数均可修改）">
        <Form.List name="card_molds">{(fields,{add,remove})=><><div className="flow-card-allocation">{fields.map(field=><div key={field.key}><Form.Item name={field.name} label={`第${field.name+1}张${field.name===fields.length-1?' · 尾卡':''}`} rules={[{required:true,message:'请填写模数'}]}><InputNumber aria-label={`第${field.name+1}张预计模数`} min={1} max={MAX_MOLDS_PER_CARD} precision={0} addonAfter="模" /></Form.Item><Button size="small" onClick={()=>remove(field.name)}>移除此卡</Button></div>)}</div><Space wrap><Button onClick={()=>form.setFieldValue('card_molds',splitPlannedMolds(molds,per))}>按默认模数重新分配</Button><Button disabled={fields.length>=MAX_CARDS_PER_PLAN} onClick={()=>add(1)}>增加一张</Button><Button disabled={!total||total>MAX_PLANNED_MOLDS} onClick={()=>{form.setFieldValue('planned_molds',total);setPreview(undefined)}}>预计模数改为分卡合计 {total} 模</Button></Space></>}</Form.List>
        <Alert type={validPlan?'success':'warning'} title={!molds&&preview?.planned_molds?`试算 ${preview.planned_molds} 模 → ${preview.count} 张 · 尾卡 ${preview.tail_molds} 模（尚未采用）`:molds?`预计 ${molds} 模 · 已分配 ${total} 模 · 差额 ${molds-total} 模`:'尚未填写预计模数'} description={!molds&&preview?.card_molds?.length?`建议逐张分配：${preview.card_molds.join('、')} 模。采用后可逐张调整。`:'改尾数或其他卡后，请保持合计一致；也可用上方按钮把预计模数改为分卡合计。'} />
      </Card>
      {data.existing_groups.some(g=>g.status==='GENERATED'&&(!data.run_id||!g.run_id)) && <Form.Item name="append_confirmed" valuePropName="checked"><Checkbox>已核对原卡，这确实是另一批预计生产计划，不是重复打印</Checkbox></Form.Item>}
      {!data.run_id && !directBatch && <details><summary>先保存明确安排建议（不创建生产任务，不用总孔代替有效孔）</summary><div className="flow-form-grid"><Form.Item name="arranged_quantity" label="本次明确安排件数（不是欠交）"><InputNumber min={1} precision={0} /></Form.Item><Form.Item name="confirmed_effective_output" label="经确认的每模有效产出"><InputNumber min={1} precision={0} /></Form.Item><Form.Item name="output_unit" label="有效产出单位"><Select allowClear options={[{value:'件/模',label:'件/模'}]} /></Form.Item><Form.Item name="output_basis" label="有效产出依据"><Input /></Form.Item></div><Form.Item name="effective_output_confirmed" valuePropName="checked"><Checkbox>已核对有效产出，未把总孔或定点数当成有效孔</Checkbox></Form.Item></details>}
      <Form.Item name="preparation_notes" label="本次待准备说明（保存服务器，不回写母版）"><Input.TextArea maxLength={2000} /></Form.Item>
      <details><summary>填写或调整本次工艺（一次加硫、洒油等）</summary>
        <Typography.Paragraph>本次调整不回写产品标准。标准模温、二烤、硬度和尺寸请在 <Button type="link" size="small" onClick={()=>setEditor(true)}>详细工艺与检验标准</Button> 设置或查看。</Typography.Paragraph>
        <Form.List name="process_adjustments">{(fields,{add,remove})=><>{fields.map((field)=><Card size="small" key={field.key} extra={<Button onClick={()=>remove(field.name)}>移除本次调整</Button>}>
          <div className="flow-form-grid"><Form.Item name={[field.name,'name']} label="工艺参数" rules={[{required:true}]}><Select options={PARAMETERS.map(([value,label])=>({value,label}))} onChange={()=>{for(const key of ['value','lower','upper','unit','raw_text'])form.setFieldValue(['process_adjustments',field.name,key],undefined)}} /></Form.Item>
          <Form.Item name={[field.name,'state']} label="确认状态" rules={[{required:true}]}><Select options={[{value:'CONFIRMED',label:'已确认本段条件'},{value:'RAW_UNCONFIRMED',label:'待核，仅保存'},{value:'NOT_APPLICABLE',label:'本段不适用'}]} /></Form.Item>
          <Form.Item noStyle shouldUpdate>{({getFieldValue})=>{
            const name=getFieldValue(['process_adjustments',field.name,'name'])
            if(!name)return null
            return NUMERIC_PARAMETERS.has(name)?<>
              <Form.Item name={[field.name,'value']} label="固定值（若采用范围则留空）"><Input inputMode="decimal" /></Form.Item>
              {([['lower','下限'],['upper','上限'],['unit',name==='primary_curing_time'?'单位（s）':'原单位']] as const).map(([key,label])=><Form.Item key={key} name={[field.name,key]} label={label}><Input /></Form.Item>)}
            </>:<Form.Item name={[field.name,'raw_text']} label="本次要求"><Input placeholder={name==='oil'?'例如 不洒油 / 少量':''} /></Form.Item>
          }}</Form.Item>
          <Form.Item name={[field.name,'source']} label="本次调整出处/依据" rules={[{required:true}]}><Input /></Form.Item></div>
        </Card>)}<Button onClick={()=>add({state:'RAW_UNCONFIRMED'})}>增加本次调整</Button></>}</Form.List>
      </details>
      {currentContext.conflicts.map((problem)=><Card key={problem.key} size="small" title={`${inspectionItemLabel(problem.name)} · ${problem.stage||'原阶段待核'}`}><Table rowKey="id" size="small" dataSource={problem.sources} pagination={false} scroll={{x:600}} columns={[{title:'原值与单位',render:(_,c)=>`${c.lower_limit||'无下限'}～${c.upper_limit||'无上限'} ${c.unit||'单位待核'}`},{title:'出处',render:(_,c)=>sourceLink(c)}]} /><Form.Item name={['decisions',problem.key]} label="本次明确采用（未含订单特规须维护新版本，不能写说明绕过）"><Select allowClear options={(standard?.snapshot.criteria||[]).filter((c)=>problem.sources.some((v)=>v.id===c.id)).map((c)=>({value:c.id,label:`${inspectionItemLabel(c.name)} · ${flowLimitText(c)} · 已选v${standard?.version}`}))} /></Form.Item></Card>)}
      </Form>
      <Typography.Title level={4}>{count?`${molds||0}模 → ${count}张 · ${allocation.join(' + ')}模`:preview?.planned_molds?`试算 ${preview.planned_molds} 模 → ${preview.count} 张 · 尾卡 ${preview.tail_molds} 模（尚未采用）`:'填写预计模数后自动分卡'}</Typography.Title>
      {standard && <><Typography.Paragraph>本次要测：{standard.snapshot.criteria.filter(c=>c.follow_package!==false&&c.limit_mode!=='NONE').map((c)=>`${inspectionItemLabel(c.name)} ${flowLimitText(c)}`).join('；')||'该版没有已确认测项'}</Typography.Paragraph><Typography.Paragraph>适用工序：{Object.entries(standard.snapshot.route||{}).filter(([k,v])=>k!=='confirmed'&&v).map(([k])=>({molding:'成型实测',patrol:'巡检',deburr:'毛边',bake:'二烤',baked_hardness:'烤后硬度',inspection:'品检员'} as Record<string,string>)[k]||k).join(' → ')}；巡检每{standard.snapshot.packaging?.patrol_every_molds||'待确认'}模，与每包模数分开。</Typography.Paragraph></>}
      {preview && <Alert type={preview.count?'info':'warning'} title={preview.count?`不落库预览：${preview.count}张，尾包${preview.tail_molds}模`:'尚无可分卡的试算结果'} description={<>{preview.snapshot?.plan_basis}{!molds&&preview.planned_molds&&<Button onClick={()=>{form.setFieldsValue({planned_molds:preview.planned_molds,card_molds:preview.card_molds||splitPlannedMolds(preview.planned_molds,per)});clearSamples();setPreview(undefined)}}>采用此建议：{preview.planned_molds} 模</Button>}</>} />}
      <Space wrap><FlowPrintLayout value={paperLayout} onChange={layout=>{setPaperLayout(layout);clearSamples()}} disabled={busy} />
      <Checkbox disabled={busy} checked={secondInspection} onChange={e=>{setSecondInspection(e.target.checked);clearSamples()}}>本次打印需要二检（品检员&emsp;一检：___&emsp;二检：___）</Checkbox></Space>
      <Space wrap>{(['FIRST','LAST'] as const).map(position=><Button key={position} disabled={addingAppearance||preparationBlocked} loading={busy} onClick={()=>void perform(async()=>{const url=await flowApi.sample({...await payload(),sample_position:position,second_inspection:secondInspection,paper_layout:paperLayout});const old=sampleUrls.current[position];if(old)URL.revokeObjectURL(old);sampleUrls.current[position]=url;setSamples({...sampleUrls.current})})}>{paperLayout==='A4_TWO_UP'?(position==='FIRST'?'看首页样张':'看末页样张'):(position==='FIRST'?'看首卡样张':'看尾卡样张')}（不发号）</Button>)}</Space>
      {Object.entries(samples).map(([position,url])=><Card size="small" key={position} title={`${position==='FIRST'?'首':'末'}页样张 · 未发号、无真实二维码`}><a href={url} target="_blank" rel="noopener noreferrer">打开样张PDF（非正式卡）</a><object data={url} type="application/pdf" aria-label={`${position}纸卡样张`} style={{width:'100%',height:420}}>此设备请点击上方链接查看PDF</object></Card>)}
      <Space wrap><Button disabled={addingAppearance||preparationBlocked} loading={busy} onClick={()=>void perform(async()=>{setPreview(await flowApi.preview(await payload()))})}>预览（不保存，只读可用）</Button><Button disabled={disabled||addingAppearance||preparationBlocked} loading={busy} onClick={()=>void save(false)}>保存本次准备</Button><Button type="primary" disabled={disabled||addingAppearance||preparationBlocked||!validPlan||!standard||standard.status!=='ACTIVE'} loading={busy} onClick={()=>void save(true)}>生成{count?` ${count} 张`:''}并准备打印</Button></Space>
      {count && count>100 && <Alert type="info" title="超过100张将分批打印；本次先准备前100张，余卡在原卡组翻页打印，不重新发号。" />}
      {group && <Typography.Paragraph copyable>同一草稿ID：{group.id} · 版本{group.revision}；保存只更新本组。</Typography.Paragraph>}
    </Card>}
    {error && <Alert type="error" title={group?.status==='GENERATED'?'卡已生成，打印尚未完成；请继续原打印任务，不重新制卡':'尚未完成，请核对服务器原结果'} description={error} />}
    {printResults}
    <details><summary>独立扫码查卡</summary>{lookup}</details>
    <details><summary>设置（普通制卡无需先发布模板）</summary>{settings}</details>
    {(editor||adopting) && <StandardEditor key={adopting?.adoption_key||'edit'} data={data} open adopt={adopting} close={()=>{setEditor(false);setAdopt(undefined);setDismissedAdopt(true)}} changed={refresh} onActivated={adoptActivated} />}
    {productEditor && productDetail.data && <Suspense fallback={<Typography.Text>正在打开产品资料…</Typography.Text>}><ProductSpecificationDrawer open specification={productDetail.data} onClose={()=>{setProductEditor(false);void productDetail.refetch();refresh()}} materialFirst /></Suspense>}
    {productEditor && !productDetail.data && <Alert type={productDetail.isError?'error':'info'} title={productDetail.isError?'产品资料读取失败，可关闭后重试':'正在读取这条产品资料…'} action={<Button onClick={()=>setProductEditor(false)}>关闭</Button>} />}
  </>
}
