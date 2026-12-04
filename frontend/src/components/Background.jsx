import { useEffect } from 'react'
import { useStore } from '../store'

export function gradientCss(bg) {
  const stops = (bg.stops || []).map((s) => `${s.color} ${s.at}%`).join(', ')
  if (bg.shape === 'radial') return `radial-gradient(circle at center, ${stops})`
  if (bg.shape === 'conic') return `conic-gradient(from ${bg.angle}deg at center, ${stops})`
  return `linear-gradient(${bg.angle}deg, ${stops})`
}

function brightness(color) {
  const n = parseInt(color.slice(1), 16)
  return (0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255
}

// Text stays readable: a pale background gets dark text and everything else gets light text.
function wantsDark(bg, mode) {
  if (bg.type === 'white') return false
  if (bg.type === 'black' || bg.type === 'image') return true
  if (bg.type === 'gradient') {
    const stops = bg.stops || []
    return stops.reduce((sum, s) => sum + brightness(s.color), 0) / Math.max(1, stops.length) < 0.55
  }
  if (mode === 'dark' || mode === 'light') return mode === 'dark'
  return window.matchMedia('(prefers-color-scheme: dark)').matches
}

export default function Background() {
  const bg = useStore((s) => s.prefs?.background) || { type: 'default' }
  const mode = useStore((s) => s.prefs?.mode)
  const accent = useStore((s) => s.prefs?.accent)

  useEffect(() => {
    if (accent) document.documentElement.style.setProperty('--color-accent', accent)
    else document.documentElement.style.removeProperty('--color-accent')
  }, [accent])

  useEffect(() => {
    const apply = () => document.documentElement.classList.toggle('dark', wantsDark(bg, mode))
    apply()
    document.body.classList.toggle('custom-background', bg.type !== 'default')
    const system = window.matchMedia('(prefers-color-scheme: dark)')
    system.addEventListener('change', apply)
    return () => system.removeEventListener('change', apply)
  }, [bg, mode])

  if (bg.type === 'default') return null
  const style = bg.type === 'black' ? { background: '#000' }
    : bg.type === 'white' ? { background: '#fff' }
    : bg.type === 'gradient' ? { background: gradientCss(bg) }
    : { backgroundImage: `url(/api/me/assets/${bg.asset}/file?inline=1)`, backgroundSize: 'cover', backgroundPosition: 'center',
        opacity: bg.opacity / 100, filter: `blur(${bg.blur}px)`, transform: 'scale(1.05)' }
  return (
    <>
      {bg.type === 'image' && <div aria-hidden className="fixed inset-0 -z-20 bg-black" />}
      <div aria-hidden className="pointer-events-none fixed inset-0 -z-10" style={style} />
    </>
  )
}
