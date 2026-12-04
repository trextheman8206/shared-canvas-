import { useStore } from './store'

// The last few things that went wrong in this window travel with a report, to help find the cause.
export const recentErrors = []
window.addEventListener('error', (e) => { recentErrors.push(String(e.message)); recentErrors.splice(0, recentErrors.length - 5) })
window.addEventListener('unhandledrejection', (e) => { recentErrors.push(String(e.reason)); recentErrors.splice(0, recentErrors.length - 5) })

export async function loadBugs() {
  const r = await fetch('/api/me/bugs').catch(() => null)
  if (!r?.ok) return null
  const data = await r.json()
  useStore.setState({ bugCount: data.open })
  return data.bugs
}
