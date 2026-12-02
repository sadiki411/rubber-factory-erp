import { Checkbox, Form, Space, Typography } from 'antd'
import { inspectionCategoryLabel, type PaperInspectionOption } from '../customerInspection'
import { inspectionItemLabel } from '../inspectionItemLabel'

export function OptionalPaperInspection({ options, name, disabled }: {
  options: PaperInspectionOption[]; name: string | string[]; disabled?: boolean
}) {
  if (!options.length) return null
  return <>
    <Typography.Paragraph type="secondary">硬度按原表和实际工序必印；其余检验项默认不印，需要才勾选。未选项目仍可查原表。</Typography.Paragraph>
    <Form.Item name={name} label="选印检验项目" style={{marginBottom:0}}>
      <Checkbox.Group disabled={disabled} style={{display:'block'}}>
        <Space orientation="vertical" style={{width:'100%'}}>
          {['2001','6001'].map(category=>{
            const items=options.filter(option=>option.category===category)
            return items.length>0&&<section key={category} aria-label={inspectionCategoryLabel(category)}>
              <Typography.Text strong>{inspectionCategoryLabel(category)}</Typography.Text>
              <Space wrap size={[12,8]} style={{display:'flex',marginTop:6}}>
                {items.map(item=><Checkbox key={item.id} value={item.id}>
                  {inspectionItemLabel(item.item)} · {item.lower&&item.upper?`${item.lower}～${item.upper}`:item.lower?`≥ ${item.lower}`:`≤ ${item.upper}`} {item.unit}
                </Checkbox>)}
              </Space>
            </section>
          })}
        </Space>
      </Checkbox.Group>
    </Form.Item>
  </>
}
