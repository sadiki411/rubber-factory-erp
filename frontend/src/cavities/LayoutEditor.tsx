import { useState } from 'react'
import { Alert, Button, Checkbox, InputNumber, Select } from 'antd'
import { CavityDrawing } from './CavityDrawing'
import { initialLayout, kinds, rowsOf, shapes, type Diagram, type Layout } from './layout'

interface Props {
  data: Diagram
  busy: boolean
  cancel: () => void
  save: (command: object) => void
}

export function LayoutEditor({ data, busy, cancel, save }: Props) {
  const [layout, setLayout] = useState<Layout>(data.layout || initialLayout)
  const [sync, setSync] = useState(false)
  const [row, setRow] = useState(1)
  const grouped = layout.kind.startsWith('double')
  const offset = layout.kind.endsWith('offset')
  const rows = rowsOf(layout)
  const selected = rows[Math.min(row, rows.length) - 1]
  const count = rows.reduce((sum, r) => sum + r.count, 0)
  const total = count - layout.hidden.length
  const mismatch = data.default_cavities !== total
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
    if (n && n !== selected.base) overrides[selected.row] = n
    else delete overrides[selected.row]
    update({ overrides })
  }
  const number = (label: string, field: 'rows' | 'columns' | 'even_columns') =>
    <label>{label}<InputNumber aria-label={label} min={1} max={100} precision={0} value={layout[field]} onChange={v => v && update({ [field]: v })}/></label>
  const mark = (label: string, field: 'hinge' | 'stamp', choices: string[]) =>
    <label>{label}<Select aria-label={label} value={layout[field]} options={['', ...choices].map(value => ({ value, label: value || '无' }))} onChange={v => update({ [field]: v })}/></label>
  return <div className="cad-workspace cad-editor">
    <aside className="cad-panel">
      <h3>编辑穴位布局</h3>
      <div className="cad-fields">
        <label className="cad-full">排布方式<Select aria-label="排布方式" value={layout.kind}
          options={Object.entries(kinds).map(([value, label]) => ({ value, label }))}
          onChange={kind => update({ kind })}/></label>
        {number(grouped ? '大行数' : '行数', 'rows')}
        {number(grouped ? offset ? '上排孔数' : '每排孔数' : offset ? '奇数行列数' : '列数', 'columns')}
        {offset && number(grouped ? '下排孔数' : '偶数行列数', 'even_columns')}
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
      {count <= 4096 ? <CavityDrawing layout={layout} asset={data.asset_code} points={data.points} editing
        onPick={({ code, number }) => update({ hidden: number ? [...layout.hidden, code] : layout.hidden.filter(c => c !== code) })}/>
        : <Alert type="warning" title="请减少至 4096 个位置以内"/>}
      <div className="cad-totals">生成总孔数 <b>{total}</b> 台账默认 <b>{data.default_cavities ?? '未填'}</b> 空位 {layout.hidden.length}</div>
      {mismatch && <Checkbox checked={sync} onChange={e => setSync(e.target.checked)}>孔数不同，同步台账默认孔数为 {total}（不改历史生产）</Checkbox>}
      <p>坐标从机台后侧左上角起，顺号跳过空位。尺寸为标注值，图形仅作定位示意。</p>
      <div className="cad-tools">
        <Button onClick={cancel} disabled={busy}>取消</Button>
        <Button type="primary" loading={busy} disabled={!total || count > 4096} onClick={() => save({
          action: 'LAYOUT', layout, sync_default: mismatch && sync, expected_default: data.default_cavities,
        })}>保存穴位图</Button>
      </div>
    </section>
  </div>
}
