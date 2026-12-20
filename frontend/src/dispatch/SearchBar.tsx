import { DownOutlined } from '@ant-design/icons'
import { choices, type Field, type ProductName, type Search } from './search'

export function SearchBar({ sources, query, change }: {
  sources: ProductName[]
  query: Search
  change: (query: Search) => void
}) {
  function input(field: Field, name: string) {
    const term = query[field]
    const update = (text: string, exact: boolean) => change({ ...query, [field]: { text, exact } })
    return <div className="dp-search-field">
      <input type="search" aria-label={name} value={term?.text || ''} placeholder={'搜' + name} autoComplete="off"
        onChange={event => update(event.target.value, false)} />
      <div className="dp-pick">
        <DownOutlined />
        <select aria-label={'点选' + name} value={term?.exact ? term.text : ''}
          onChange={event => update(event.target.value, true)}>
          <option value="">全部{name}</option>
          {choices(sources, field, query).map(value => <option key={value} value={value}>{value}</option>)}
        </select>
      </div>
    </div>
  }
  return <div className="dp-search">
    {input('specification', '规格')}
    {input('material', '材质')}
    <button type="button" onClick={() => change({})}>清空</button>
  </div>
}
