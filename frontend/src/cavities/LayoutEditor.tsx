import { useState } from 'react'
import { Alert, App, Button, Checkbox, InputNumber, Select } from 'antd'
import { CavityDrawing } from './CavityDrawing'
import { geometry, kinds, presetLayout, presets, reverseCode, reverseExceptions, rowsOf, shapes, type Diagram, type Layout } from './layout'

interface Props {
  data: Diagram
  busy: boolean
  cancel: () => void
  save: (command: object) => void
}

export function LayoutEditor({ data, busy, cancel, save }: Props) {
  const { message } = App.useApp()
  const originalOrder = data.layout?.row_order ?? 'top-down'
  const [layout, setLayout] = useState<Layout>(() => data.layout ? { ...data.layout, row_order: originalOrder } : presetLayout(data.default_cavities))
  const [preserve, setPreserve] = useState(true)
  const [sync, setSync] = useState(false)
  const [row, setRow] = useState(1)
  const grouped = layout.kind.startsWith('double')
  const offset = layout.kind.endsWith('offset')
  const bottomUp = layout.row_order === 'bottom-up'
  const changed = !!data.layout && layout.row_order !== originalOrder
  const remap = changed && preserve && data.points.length > 0
  const length = layout.rows * (grouped ? 2 : 1)
  // The request keeps exceptions in the original numbering. Only the preview is reversed.
  const preview = remap ? reverseExceptions(layout, length) : layout
  const points = remap ? data.points.map(p => ({ ...p, code: reverseCode(p.code, length) })) : data.points
  const rows = rowsOf(preview)
  const original = data.layout && rowsOf(data.layout)
  const incompatible = remap && original && (data.layout?.kind !== layout.kind || length !== original.length ||
    rows.some((r, i) => r.count !== original[length - i - 1].count))
  const selected = rows[Math.min(row, rows.length) - 1]
  const count = rows.reduce((sum, r) => sum + r.count, 0)
  const total = count - layout.hidden.length
  const mismatch = data.default_cavities !== total
  const preset = (n: number) => {
    const next = presetLayout(n, layout)
    const valid = new Set(geometry(next).cells.map(c => c.code))
    if (data.points.some(p => (p.status !== 'CLEAR' || p.repairs) && !valid.has(p.code))) {
      void message.warning('该预设会移除有定点或修模履历的孔，无法缩孔。')
      return
    }
    setLayout(next)
    setRow(1)
    setSync(false)
  }
  const update = (delta: Partial<Layout>) => {
    const next = { ...layout, ...delta }
    const rowCount = rowsOf(next).length
    next.overrides = Object.fromEntries(Object.entries(next.overrides).filter(([n]) => Number(n) <= rowCount))
    const limits = rowsOf(next)
    next.hidden = next.hidden.filter(code => {
      const [r, c] = code.slice(1).split('-C').map(Number)
      return c <= limits[r - 1]?.count
    })
    setLayout(next)
    setSync(false)
  }
  const adjustRow = (n: number | null) => {
    const overrides = { ...layout.overrides }
    const key = remap ? length + 1 - selected.row : selected.row
    if (n && n !== selected.base) overrides[key] = n
    else delete overrides[key]
    update({ overrides })
  }
  const number = (label: string, field: 'rows' | 'columns' | 'even_columns') =>
    <label>{label}<InputNumber aria-label={label} min={1} max={100} precision={0} value={layout[field]} onChange={v => v && update({ [field]: v })}/></label>
  const mark = (label: string, field: 'hinge' | 'stamp', choices: string[]) =>
    <label>{label}<Select aria-label={label} value={layout[field]} options={['', ...choices].map(value => ({ value, label: value || '无' }))} onChange={v => update({ [field]: v })}/></label>
  return <div className="cad-workspace cad-editor">
    <aside className="cad-panel">
      <h3>编辑穴位布局</h3>
      <b>常用快捷预设</b>
      <div className="cad-presets">{presets.map(n => <Button key={n} onClick={() => preset(n)}
        aria-label={`${n}孔 (${Math.sqrt(n)}×${Math.sqrt(n)})`}>
        <strong>{n}孔</strong><small>{Math.sqrt(n)}×{Math.sqrt(n)}</small>
      </Button>)}</div>
      <div className="cad-fields">
        <label className="cad-full">行号方向<Select aria-label="行号方向" value={layout.row_order}
          options={[{ value: 'bottom-up', label: '从外向活页孔递增（下→上，默认）' }, { value: 'top-down', label: '从后向前递增（上→下，旧版）' }]}
          onChange={row_order => { setPreserve(true); update({ row_order }) }}/></label>
        {changed && !!data.points.length && <div className="cad-full cad-remap">
          <Checkbox checked={preserve} onChange={e => setPreserve(e.target.checked)}>保持已标红点/死穴实际物理位置不变（自动重算行坐标）</Checkbox>
          {!preserve && <Alert type="warning" title="保留原坐标编号，定点及履历将随行号移动到另一侧。"/>}
          {incompatible && <Alert type="error" title="保留位置时总排数、排布及每排孔数须与原图对应。请先单独换排，核对奇偶排孔数。"/>}
        </div>}
        <label className="cad-full">排布方式<Select aria-label="排布方式" value={layout.kind}
          options={Object.entries(kinds).map(([value, label]) => ({ value, label }))}
          onChange={kind => update({ kind })}/></label>
        {number(grouped ? '大行数' : '行数', 'rows')}
        {number(grouped ? offset ? bottomUp ? '外排孔数' : '上排孔数' : '每排孔数' : offset ? '奇数行列数' : '列数', 'columns')}
        {offset && number(grouped ? bottomUp ? '里排孔数' : '下排孔数' : '偶数行列数', 'even_columns')}
        <label>孔形示意<Select aria-label="孔形示意" value={layout.shape} options={Object.entries(shapes).map(([value, label]) => ({ value, label }))} onChange={shape => update({ shape })}/></label>
        {(['width', 'height'] as const).map((key, index) => <label key={key}>{index ? '宽' : '长'} (mm)
          <InputNumber min={0.1} max={10000} precision={1} value={layout[key]} placeholder="未测" onChange={v => update({ [key]: v })}/></label>)}
        {mark('活页孔侧', 'hinge', ['前', '后', '左', '右'])}
        {mark('钢印角', 'stamp', ['左前', '右前', '左后', '右后'])}
      </div>
      <details><summary>单排微调 · 已调 {Object.keys(layout.overrides).length} 排</summary>
        <div className="cad-fields">
          <label>选择排号<Select aria-label="选择排号" value={selected.row} onChange={setRow} options={rows.map(r => ({ value: r.row, label: r.label }))}/></label>
          <label>本排孔数<InputNumber min={1} max={100} precision={0} value={selected.count} onChange={adjustRow}/></label>
        </div>
        <Button block onClick={() => adjustRow(null)}>恢复本排默认孔数</Button>
      </details>
    </aside>
    <section className="cad-panel">
      {count <= 4096 ? <CavityDrawing layout={preview} asset={data.asset_code} points={points} editing
        onPick={({ code, number }) => {
          const key = remap ? reverseCode(code, length) : code
          if (number && data.points.some(p => p.code === key && (p.status !== 'CLEAR' || p.repairs))) {
            void message.warning('有定点或修模履历的孔不能隐藏')
            return
          }
          update({ hidden: number ? [...layout.hidden, key] : layout.hidden.filter(c => c !== key) })
        }}/>
        : <Alert type="warning" title="请减少至 4096 个位置以内"/>}
      <div className="cad-totals">生成总孔数 <b>{total}</b> 台账默认 <b>{data.default_cavities ?? '未填'}</b> 空位 {layout.hidden.length}</div>
      {mismatch && <Checkbox checked={sync} onChange={e => setSync(e.target.checked)}>孔数不同，同步台账默认孔数为 {total}（不改历史生产）</Checkbox>}
      <p>下模坐标从{bottomUp ? '操作员前侧左下角' : '机台后侧左上角'}起，顺号跳过空位。尺寸为标注值，图形仅作定位示意。</p>
      <div className="cad-tools">
        <Button onClick={cancel} disabled={busy}>取消</Button>
        <Button type="primary" loading={busy} disabled={!total || count > 4096 || !!incompatible} onClick={() => save({
          action: 'LAYOUT', layout, remap_rows: remap, sync_default: mismatch && sync, expected_default: data.default_cavities,
        })}>保存穴位图</Button>
      </div>
    </section>
  </div>
}
