import { useState } from 'react'
import { quantity } from './format'
import type { Source, Step, WorkLog } from './types'

export function OutputField({ log, source, step }: { log: WorkLog; source: Source; step: Step }) {
  if (source.customer === 'A' || source.archived || step === 'WHOLE' || step === 'MACHINE') return null
  const same = log.source.customer === source.customer && log.source.product_id === source.product_id
  const rate = (same && log.pieces_per_pack_snapshot) || source.pieces_per_pack
  const packs = same ? log.pack_count : null
  const pieces = same ? log.output_pieces : null
  if (!rate && source.customer === 'C') return <small>可直接完工。补录包数前请先在产品规格设每包固定件数。</small>
  return <Amount key={source.customer + '-' + source.product_id} rate={rate} both={source.customer === 'B' && !!rate}
    packs={packs} pieces={pieces} />
}

function Amount({ rate, both, packs, pieces }: {
  rate?: number | null
  both: boolean
  packs?: number | null
  pieces?: number | null
}) {
  const [byPack, setByPack] = useState(!!rate && (!both || !!packs))
  const [value, setValue] = useState(String(packs ?? pieces ?? ''))
  const unit = byPack ? '包数' : '件数'
  const multiplier = byPack ? rate! : 1
  const valid = /^[1-9][0-9]*$/.test(value) && Number(value) * multiplier <= 2147483647
  return <div className="dp-amount">
    {byPack && <input type="hidden" name="expected_pieces_per_pack" value={multiplier} />}
    <div className="dp-amount-line">
      <label>{unit}（选填）
        <input key={unit} name={byPack ? 'pack_count' : 'output_pieces'} inputMode="numeric"
          pattern="[1-9][0-9]*" placeholder="可留空" value={value} onChange={event => {
            const input = event.target
            input.setCustomValidity(Number(input.value) * multiplier > 2147483647 ? '件数过大，请核对' : '')
            setValue(input.value)
          }} />
      </label>
      {both && <button type="button" onClick={() => { setByPack(!byPack); setValue('') }}>
        改填{byPack ? '件数' : '包数'}
      </button>}
    </div>
    {value && !valid ? <small role="alert">请核对{unit}，填正整数或留空</small> : byPack &&
      <small>每包 {quantity(rate)} 件{value && <b> · 共 {quantity(Number(value) * multiplier)} 件</b>}</small>}
  </div>
}
