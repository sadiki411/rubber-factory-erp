import {
  AppstoreOutlined,
  BarChartOutlined,
  FileExcelOutlined,
  InboxOutlined,
  HomeOutlined,
  LogoutOutlined,
  MenuOutlined,
  OrderedListOutlined,
  ProfileOutlined,
  SafetyCertificateOutlined,
  ScheduleOutlined,
  SettingOutlined,
  ToolOutlined,
} from '@ant-design/icons'
import { Alert, Avatar, Button, Drawer, Dropdown, Grid, Layout, Menu, Space, Tag, Typography } from 'antd'
import { useMemo, useState } from 'react'
import { Outlet, useLocation, useNavigate } from 'react-router-dom'
import type { User } from '../types'
import { BusinessAccessContext, canDispatchAndBrowse, canManageBusiness, ReadOnlyContext } from '../access'

const { Header, Sider, Content } = Layout

const menuItems = [
  { key: '/', icon: <HomeOutlined />, label: '工作台' },
  { key: '/mold-search', icon: <ToolOutlined />, label: '查模具 / 扫库位' },
  { key: '/operations', icon: <ScheduleOutlined />, label: '全厂待办' },
  { key: '/product-specifications', icon: <ProfileOutlined />, label: '产品规格资料' },
  { key: '/orders', icon: <OrderedListOutlined />, label: '订单管理' },
  { key: '/production', icon: <ScheduleOutlined />, label: '前端生产' },
  { key: '/quality', icon: <SafetyCertificateOutlined />, label: '品检出货' },
  { key: '/dispatch', icon: <ScheduleOutlined />, label: '后道派工' },
  { key: '/analytics', icon: <BarChartOutlined />, label: '数据分析' },
  { key: '/molds', icon: <ToolOutlined />, label: '模具台账' },
  { key: '/racks', icon: <AppstoreOutlined />, label: '货架总览' },
  { key: '/inventory', icon: <InboxOutlined />, label: '成品库存' },
  { key: '/rack-config', icon: <SettingOutlined />, label: '货架配置' },
  { key: '/imports', icon: <FileExcelOutlined />, label: '模具 Excel 导入' },
]

interface Props {
  user?: User
  onLogout: () => Promise<void>
}

export function AppShell({ user, onLogout }: Props) {
  const navigate = useNavigate()
  const location = useLocation()
  const screens = Grid.useBreakpoint()
  const desktop = !!screens.lg
  const [drawerOpen, setDrawerOpen] = useState(false)
  const canViewAnalytics = canManageBusiness(user)
  const dispatchAndBrowse = canDispatchAndBrowse(user)
  const selectedKey = useMemo(() => {
    if (location.pathname.startsWith('/order-overview/')) return '/orders'
    const item = [...menuItems].reverse().find((entry) => entry.key === '/' ? location.pathname === '/' : location.pathname.startsWith(entry.key))
    return item?.key || '/'
  }, [location.pathname])

  const menu = (
    <Menu
      mode="inline"
      selectedKeys={[selectedKey]}
      items={[
        { type: 'group', label: '工作台', children: menuItems.filter((item) => (!dispatchAndBrowse && item.key === '/') || ['/operations', '/mold-search'].includes(item.key)) },
        { type: 'group', label: '订单与生产', children: menuItems.filter((item) => ['/orders', '/production'].includes(item.key)) },
        { type: 'group', label: '品检与出货', children: menuItems.filter((item) => item.key === '/quality' || ((canViewAnalytics || dispatchAndBrowse) && item.key === '/dispatch')) },
        { type: 'group', label: '库存与模具', children: menuItems.filter((item) => ['/inventory', '/molds', '/racks'].includes(item.key)) },
        { type: 'group', label: canViewAnalytics ? '资料与分析' : '资料', children: menuItems.filter((item) => item.key === '/product-specifications' || (canViewAnalytics && item.key === '/analytics')) },
        dispatchAndBrowse ? null : { type: 'group', label: '设置', children: menuItems.filter((item) => ['/rack-config', '/imports'].includes(item.key)) },
      ]}
      onClick={({ key }) => {
        navigate(key)
        setDrawerOpen(false)
      }}
    />
  )

  return (
    <ReadOnlyContext value={Boolean(user?.read_only)}><Layout className="app-layout">
      {desktop ? (
        <Sider width={236} theme="light" className="app-sider">
          <div className="brand-block">
            <div className="brand-mark">橡</div>
            <div>
              <Typography.Title level={4}>橡胶工厂 ERP</Typography.Title>
              <Typography.Text type="secondary">生产 · 品检 · 模具</Typography.Text>
            </div>
          </div>
          <div className="sider-menu-scroll">{menu}</div>
          <div className="sider-footer">生产 · 品检 · 模具</div>
        </Sider>
      ) : (
        <Drawer
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          placement="left"
          size={286}
          styles={{ body: { padding: 0 } }}
          title={<span className="mobile-drawer-title"><span className="brand-mark small">橡</span> 橡胶工厂 ERP</span>}
        >
          {menu}
        </Drawer>
      )}

      <Layout>
        <Header className="app-header">
          <Space>
            {!desktop && <Button type="text" className="mobile-nav-button" icon={<MenuOutlined />} onClick={() => setDrawerOpen(true)} aria-label="打开导航" />}
            {dispatchAndBrowse
              ? <Button type="primary" size="large" onClick={() => navigate('/dispatch', { replace: true })}>回到派工</Button>
              : !desktop && <Typography.Text strong>橡胶工厂 ERP</Typography.Text>}
          </Space>
          <Dropdown
            trigger={['click']}
            menu={{
              items: [{ key: 'logout', label: '退出登录', icon: <LogoutOutlined /> }],
              onClick: ({ key }) => key === 'logout' && void onLogout(),
            }}
          >
            <Button type="text" className="user-button">
              <Avatar size="small">{(user?.display_name || user?.username || '管').slice(0, 1)}</Avatar>
              <span className="user-name">{user?.display_name || user?.username || '管理员'}</span>
              {user?.read_only && <Tag color="blue">只读</Tag>}
            </Button>
          </Dropdown>
        </Header>
        <Content className="app-content">
          {user?.read_only && <Alert banner showIcon type="info" title={dispatchAndBrowse
            ? '这里仅可查看。要安排工作，请点「回到派工」。'
            : '当前为只读测试账号，可查看获准的业务资料。'} />}
          <BusinessAccessContext value={canViewAnalytics}><Outlet /></BusinessAccessContext>
        </Content>
      </Layout>
    </Layout></ReadOnlyContext>
  )
}
