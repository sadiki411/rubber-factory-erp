import { Alert, Button, Modal, Result, Skeleton } from 'antd'
import { type QueryClient, useQuery, useQueryClient } from '@tanstack/react-query'
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { lazy, Suspense, useEffect } from 'react'
import { authApi, ApiError } from './api/client'
import { BUSINESS_ACCESS_DENIED, canDispatchAndBrowse, canManageBusiness } from './access'
import { AppShell } from './components/AppShell'
import { LoginPage } from './pages/LoginPage'
import type { SessionResponse } from './types'

const DashboardPage = lazy(() => import('./pages/DashboardPage').then((module) => ({ default: module.DashboardPage })))
const AnalyticsPage = lazy(() => import('./pages/AnalyticsPage').then((module) => ({ default: module.AnalyticsPage })))
const DispatchPage = lazy(() => import('./dispatch/DispatchPage'))
const ImportPage = lazy(() => import('./pages/ImportPage').then((module) => ({ default: module.ImportPage })))
const MoldDetailPage = lazy(() => import('./pages/MoldDetailPage').then((module) => ({ default: module.MoldDetailPage })))
const MoldsPage = lazy(() => import('./pages/MoldsPage').then((module) => ({ default: module.MoldsPage })))
const OrdersPage = lazy(() => import('./pages/OrdersPage').then((module) => ({ default: module.OrdersPage })))
const OperationsPage = lazy(() => import('./pages/OperationsPage').then((module) => ({ default: module.OperationsPage })))
const IntegrationPreviewPage = lazy(() => import('./pages/IntegrationPreviewPage').then((module) => ({ default: module.IntegrationPreviewPage })))
const OrderOverviewPage = lazy(() => import('./pages/OrderOverviewPage').then((module) => ({ default: module.OrderOverviewPage })))
const ProductionPage = lazy(() => import('./pages/ProductionPage').then((module) => ({ default: module.ProductionPage })))
const ProductionRecordPage = lazy(() => import('./pages/ProductionRecordPage').then((module) => ({ default: module.ProductionRecordPage })))
const FlowCardsPage = lazy(() => import('./pages/FlowCardsPage').then((module) => ({ default: module.FlowCardsPage })))
const FlowCardDetailPage = lazy(() => import('./pages/FlowCardsPage').then((module) => ({ default: module.FlowCardDetailPage })))
const ProductSpecificationsPage = lazy(() => import('./pages/ProductSpecificationsPage').then((module) => ({ default: module.ProductSpecificationsPage })))
const QualityPage = lazy(() => import('./pages/QualityPage').then((module) => ({ default: module.QualityPage })))
const RackConfigPage = lazy(() => import('./pages/RackConfigPage').then((module) => ({ default: module.RackConfigPage })))
const RacksPage = lazy(() => import('./pages/RacksPage').then((module) => ({ default: module.RacksPage })))
const InventoryPage = lazy(() => import('./pages/InventoryPage').then((module) => ({ default: module.InventoryPage })))
const InventoryLocationPage = lazy(() => import('./pages/InventoryPage').then((module) => ({ default: module.InventoryLocationPage })))
const MoldRackLocationPage = lazy(() => import('./pages/MoldRackLocationPage').then((module) => ({ default: module.MoldRackLocationPage })))
const PublicInventoryLocationPage = lazy(() => import('./pages/PublicInventoryLocationPage').then((module) => ({ default: module.PublicInventoryLocationPage })))

const sessionKey = ['session'] as const
const CavityPage = lazy(() => import('./cavities/CavityPage'))

function sessionScope(session?: SessionResponse) {
  const user = session?.authenticated ? session.user : undefined
  return user ? [user.id, !!user.read_only, canManageBusiness(user), !!user.dispatch_only, canDispatchAndBrowse(user)].join(':') : 'anonymous'
}

function clearSessionData(queryClient: QueryClient) {
  // Production responses and open confirmations can contain settlements as well as analysis data.
  Modal.destroyAll()
  queryClient.removeQueries({ predicate: ({ queryKey }) => queryKey[0] !== 'session' })
  queryClient.getMutationCache().clear()
}

function BusinessForbidden() {
  return <Result status="403" title="无权查看经营与绩效数据" extra={<Button type="primary" href="/">返回工作台</Button>} />
}

export function App() {
  const location = useLocation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const moldRackPath = /^\/mold-rack\/slots\/[^/]+\/?$/.test(location.pathname)
  const inventoryLocationPath = /^\/inventory\/locations\/[^/]+\/?$/.test(location.pathname)
  const appWebView = /DongXiangERP\//.test(window.navigator.userAgent)
  const manageMoldRack = moldRackPath && appWebView && new URLSearchParams(location.search).get('mode') === 'manage'
  const publicLocationPath = (moldRackPath && !manageMoldRack) || (inventoryLocationPath && !appWebView)
  const sessionQuery = useQuery({
    queryKey: sessionKey,
    queryFn: async ({ signal }) => {
      try {
        const session = await authApi.session(signal)
        if (!signal.aborted && sessionScope(queryClient.getQueryData(sessionKey)) !== sessionScope(session)) clearSessionData(queryClient)
        return session
      } catch (error) {
        if (signal.aborted || !(error instanceof ApiError) || error.status !== 401) throw error
        clearSessionData(queryClient)
        return { authenticated: false } satisfies SessionResponse
      }
    },
    enabled: !publicLocationPath,
    retry: 2,
    refetchOnWindowFocus: 'always',
    refetchOnReconnect: 'always',
    refetchInterval: 60_000,
  })

  useEffect(() => {
    function onDenied() {
      const session = queryClient.getQueryData<SessionResponse>(sessionKey)
      if (!session?.authenticated || !canManageBusiness(session.user) || !session.user) return

      void queryClient.cancelQueries({ queryKey: sessionKey, exact: true })
      clearSessionData(queryClient)
      queryClient.setQueryData<SessionResponse>(sessionKey, { ...session, user: { ...session.user, can_manage_business: false } })
      void queryClient.invalidateQueries({ queryKey: sessionKey, exact: true })
    }
    window.addEventListener(BUSINESS_ACCESS_DENIED, onDenied)
    return () => window.removeEventListener(BUSINESS_ACCESS_DENIED, onDenied)
  }, [queryClient])

  if (publicLocationPath && !sessionQuery.data?.user?.dispatch_only) {
    return (
      <Suspense fallback={<div className="route-loading"><Skeleton active /></div>}>
        <Routes>
          <Route path="mold-rack/slots/:slotId" element={<MoldRackLocationPage readOnly />} />
          <Route path="inventory/locations/:locationCode" element={<PublicInventoryLocationPage />} />
        </Routes>
      </Suspense>
    )
  }

  if (sessionQuery.isLoading) {
    return <div className="boot-screen"><div className="boot-logo">橡</div><Skeleton active paragraph={{ rows: 2 }} /></div>
  }

  if (sessionQuery.isError && !sessionQuery.data) {
    return (
      <div className="fatal-screen">
        <Alert type="error" showIcon title="无法连接到系统服务" description={(sessionQuery.error as Error).message} />
        <Button onClick={() => sessionQuery.refetch()}>重新连接</Button>
      </div>
    )
  }

  if (!sessionQuery.data?.authenticated) {
    return <LoginPage onLogin={async (username, password) => {
      const session = await authApi.login(username, password)
      await queryClient.cancelQueries({ queryKey: sessionKey, exact: true })
      clearSessionData(queryClient)
      queryClient.setQueryData(sessionKey, session)
    }} />
  }

  const logout = async () => {
    await authApi.logout()
    queryClient.clear()
    window.location.assign('/')
  }

  const manageBusiness = canManageBusiness(sessionQuery.data.user)
  const dispatchAndBrowse = canDispatchAndBrowse(sessionQuery.data.user)
  if (sessionQuery.data.user?.dispatch_only) {
    return <Suspense fallback={<div className="route-loading"><Skeleton active /></div>}>
      <Routes>
        <Route path="dispatch" element={<DispatchPage key={sessionScope(sessionQuery.data)} manager={false}
          readOnly={Boolean(sessionQuery.data.user.read_only)} onLogout={logout} />} />
        <Route path="*" element={<Navigate to="/dispatch" replace />} />
      </Routes>
    </Suspense>
  }
  return (
    <Suspense fallback={<div className="route-loading"><Skeleton active /></div>}>
      <Routes>
        {dispatchAndBrowse && <>
          <Route index element={<Navigate to="/dispatch" replace />} />
          <Route path="dispatch" element={<DispatchPage key={sessionScope(sessionQuery.data)} manager={false}
            readOnly={false} onLogout={logout} onBrowse={() => navigate('/operations')} />} />
        </>}
        <Route element={<AppShell key={sessionScope(sessionQuery.data)} user={sessionQuery.data.user} onLogout={logout} />}>
          {!dispatchAndBrowse && <Route index element={<OperationsPage />} />}
          <Route path="mold-search" element={<DashboardPage />} />
          <Route path="product-specifications" element={<ProductSpecificationsPage />} />
          <Route path="orders" element={<OrdersPage />} />
          <Route path="operations" element={<OperationsPage />} />
          <Route path="previews/integration" element={<IntegrationPreviewPage />} />
          <Route path="order-overview/:id" element={<OrderOverviewPage />} />
          <Route path="production" element={<ProductionPage />} />
          <Route path="production/records/:id" element={<ProductionRecordPage />} />
          <Route path="flow-cards" element={<FlowCardsPage />} />
          <Route path="flow-cards/cards/:id" element={<FlowCardDetailPage />} />
          <Route path="quality" element={<QualityPage />} />
          {manageBusiness && <Route path="dispatch" element={<DispatchPage manager readOnly={false} />} />}
          <Route path="analytics" element={manageBusiness ? <AnalyticsPage /> : <BusinessForbidden />} />
          <Route path="molds" element={<MoldsPage readOnly={!!sessionQuery.data.user?.read_only} hideCavities={dispatchAndBrowse} />} />
          <Route path="molds/:id" element={<MoldDetailPage readOnly={!!sessionQuery.data.user?.read_only} />} />
          {!dispatchAndBrowse && <Route path="molds/:id/cavities" element={<CavityPage />} />}
          <Route path="racks" element={<RacksPage readOnly={dispatchAndBrowse} />} />
          <Route path="inventory" element={<InventoryPage />} />
          <Route path="inventory/locations/:locationCode" element={<InventoryLocationPage />} />
          <Route path="mold-rack/slots/:slotId" element={<MoldRackLocationPage readOnly={dispatchAndBrowse} />} />
          <Route path="rack-config" element={dispatchAndBrowse ? <Navigate to="/racks" replace /> : <RackConfigPage />} />
          <Route path="imports" element={dispatchAndBrowse ? <Navigate to="/molds" replace /> : <ImportPage />} />
          <Route path="404" element={<Result status="404" title="页面不存在" extra={<Button type="primary" href="/">返回工作台</Button>} />} />
          <Route path="*" element={<Navigate to="/404" replace />} />
        </Route>
      </Routes>
    </Suspense>
  )
}
