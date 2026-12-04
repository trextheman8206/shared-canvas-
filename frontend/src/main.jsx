import { lazy, StrictMode, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import './icons.css'
import App from './App.jsx'
import { connect } from './ws.js'

connect()

const GmailPage = lazy(() => import('./components/GmailWorkspace.jsx'))
const gmailPage = location.pathname === '/gmail-assistant'

createRoot(document.getElementById('root')).render(
  <StrictMode>
    {gmailPage ? <Suspense fallback={null}><GmailPage /></Suspense> : <App />}
  </StrictMode>,
)
