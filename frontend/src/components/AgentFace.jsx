// An agent's own picture, or its first letter on its colour.
export default function AgentFace({ agent, size = 32, className = '' }) {
  const style = { width: size, height: size, flex: 'none' }
  if (agent?.picture) return <img src={`/api/agents/${agent.id}/picture?v=${agent.picture}`} alt="" style={style} className={`rounded-full object-cover ${className}`} />
  return (
    <span style={{ ...style, background: agent?.color || '#888', fontSize: size * 0.44 }} className={`flex items-center justify-center rounded-full font-bold text-white ${className}`}>
      {size > 16 ? (agent?.name || '?').slice(0, 1).toUpperCase() : ''}
    </span>
  )
}
