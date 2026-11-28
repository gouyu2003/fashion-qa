import { createContext, useContext } from 'react'
import type { Session } from './sessionApi'

export const SessionContext = createContext<{ session: Session; end: () => void } | undefined>(undefined)
export const useSession = () => useContext(SessionContext)
