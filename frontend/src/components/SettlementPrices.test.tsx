import { fireEvent, render, screen } from '@testing-library/react'
import type { PriceResult, PriceRow } from '../api/settlementPrices'
import { SettlementPrices } from './SettlementPrices'

const request = vi.hoisted(() => vi.fn())
vi.mock('../api/client', () => ({ apiFetch: request }))

Object.defineProperty(window, 'matchMedia', { writable: true, value: (media: string) => ({
  matches: false, media, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {},
}) })
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} }

const row: PriceRow = {
  month: '2028-07', code: '00000023', project: 'SAMPLE-N1', spec: '样件', material: 'N1', customer: '翔邦',
  product_id: 5, supply_type: 'UNKNOWN', price: '88.123456', previous_price: null, previous_month: null,
  quantity: 100, source_rows: [2, 3], order_ids: [6], status: 'NEW', reason: '已核对',
  imported_by: '', imported_at: '', batch_id: null,
}
const isolated: PriceRow = { ...row, code: '00000024', month: '2028-08', status: 'CONFLICT', reason: '缺档', product_id: null }
const saved: PriceRow = { ...row, status: 'SAVED', batch_id: 17, imported_at: '2028-08-04T08:00:00Z', imported_by: '测试人员' }
const preview: PriceResult = {
  rows: [row, isolated], token: 'sample-preview', scoped: true,
  counts: { products: 1, lines: 4, eligible: 1, conflict: 1, duplicate: 0, new: 1, changed: 0 },
  batch_id: null, created: 0, verified: 0,
}

function upload(label: string, name: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { files: [new File(['sample'], name)] } })
}

async function start() {
  render(<SettlementPrices />)
  fireEvent.click(screen.getByText('结算参考价'))
  fireEvent.click(await screen.findByText('导入翔邦月表'))
  upload('选择翔邦月表', 'sample.xls')
}

describe('manager settlement references', () => {
  beforeEach(() => { request.mockReset().mockResolvedValueOnce({ rows: [] }) })

  it('limits scoped imports to pending supply, confirms exactly the preview and compares the whole saved batch', async () => {
    request.mockResolvedValueOnce(preview)
      .mockResolvedValueOnce({ ...preview, rows: [saved, isolated], batch_id: 17, created: 1, verified: 1 })
      .mockResolvedValueOnce({ rows: [{ ...saved, quantity: 90 }] })
      .mockResolvedValueOnce({ rows: [saved] })
    await start()
    upload('选择翔邦月表', 'sample.xlsx')
    fireEvent.click(screen.getByText('补料'))
    upload('选择核准范围', 'scope.json')
    expect(screen.getByRole('radio', { name: '待核' })).toBeChecked()
    expect(screen.getByRole('radio', { name: '正常' })).toBeDisabled()
    fireEvent.click(screen.getByText('预览月表'))
    expect(await screen.findByText(/核准范围已匹配/)).toBeInTheDocument()
    expect(screen.getByText('2028-08', { selector: '.price-months b' }).parentNode).toHaveTextContent('隔离 1 条')
    expect(screen.queryByText('88.123456')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('核对导入 1 条'))
    expect(request).toHaveBeenCalledTimes(2)
    fireEvent.click(await screen.findByText('确认写入 1 条'))
    const verify = await screen.findByText('复核本批')
    expect(screen.queryByText(/测试人员/)).not.toBeInTheDocument()
    for (const [index, endpoint] of [[1, 'preview'], [2, 'confirm']] as const) {
      const [path, init] = request.mock.calls[index]
      expect(path).toBe('/api/orders/settlement-prices/' + endpoint + '/')
      expect(init.body.getAll('files').map((f: File) => f.name)).toEqual(['sample.xls', 'sample.xlsx'])
      expect(init.body.get('scope').name).toBe('scope.json')
      expect(init.body.get('supply_type')).toBe('UNKNOWN')
      expect(init.body.get('token')).toBe(index === 2 ? preview.token : null)
    }
    fireEvent.click(verify)
    expect(await screen.findByText(/本批读回结果和预览不一致/)).toBeInTheDocument()
    expect(request.mock.calls[3][0]).toBe('/api/orders/settlement-prices/?batch_id=17')
    fireEvent.click(verify)
    expect(await screen.findByText(/1 条与预览逐条一致/)).toBeInTheDocument()
    fireEvent.click(screen.getByText('显示单价和导入人'))
    expect(screen.getAllByText('88.123456')).toHaveLength(2)
    expect(screen.getByText(/测试人员/)).toBeInTheDocument()
    fireEvent.click(screen.getByText('隐藏单价和导入人'))
    expect(screen.queryByText('88.123456')).not.toBeInTheDocument()
  })

  it('invalidates a stale preview and prevents resubmission after failed confirmation', async () => {
    request.mockResolvedValueOnce({ ...preview, scoped: false })
      .mockResolvedValueOnce({ ...preview, scoped: false })
      .mockRejectedValueOnce(new Error('预览已过期'))
    await start()
    fireEvent.click(screen.getByText('预览月表'))
    expect(await screen.findByText('核对导入 1 条')).toBeInTheDocument()
    fireEvent.click(screen.getByText('正常'))
    expect(screen.queryByText('核对导入 1 条')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('预览月表'))
    fireEvent.click(await screen.findByText('核对导入 1 条'))
    fireEvent.click(await screen.findByText('确认写入 1 条'))
    expect(request.mock.calls[3][1].body.get('supply_type')).toBe('NORMAL')
    expect(await screen.findByText(/预览已过期/)).toBeInTheDocument()
    expect(screen.queryByText('核对导入 1 条')).not.toBeInTheDocument()
    upload('选择翔邦月表', 'invalid.csv')
    expect(screen.getByText('预览月表').closest('button')).toBeDisabled()
  })
})
