import { createContext, useContext } from 'react'
import type { User } from './types'

// The server remains authoritative for writes; do not promise rejected actions.
export const ReadOnlyContext = createContext(false)
export const useReadOnly = () => useContext(ReadOnlyContext)

export const BusinessAccessContext = createContext(false)
export function useCanManageBusiness() {
  const canManage = useContext(BusinessAccessContext)
  const readOnly = useReadOnly()
  return canManage && !readOnly
}

export const BUSINESS_ACCESS_DENIED = 'erp-business-access-denied'

export function canManageBusiness(user?: User) {
  return user?.can_manage_business === true && !user.read_only && !user.dispatch_only
}
