import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router'
import 'antd/dist/reset.css'
import SessionGate from './SessionGate'
import ThemeProvider from './ThemeProvider'
import './styles.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ThemeProvider>
      <BrowserRouter>
        <SessionGate />
      </BrowserRouter>
    </ThemeProvider>
  </StrictMode>,
)
