import type { Output, WorkLog } from './types'

export function enteredOutput(form: HTMLFormElement, log: WorkLog): Output {
  const data = new FormData(form)
  for (const field of ['pack_count', 'output_pieces'] as const) {
    const raw = data.get(field)
    if (raw != null) {
      if (raw === '') return log.output_pieces == null ? {} : { [field]: null }
      if (field === 'pack_count') {
        return { pack_count: Number(raw), expected_pieces_per_pack: Number(data.get('expected_pieces_per_pack')) }
      }
      return { output_pieces: Number(raw) }
    }
  }
  return {}
}
