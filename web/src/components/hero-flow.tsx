/** Source -> PILOT -> verified. The dashes stand still when the reader asks for less motion (index.css). */
export function HeroFlow() {
  const sources = [["CRM", 56], ["Warehouse portal", 180], ["Procurement", 304]] as const
  return (
    <svg viewBox="0 0 560 360" className="w-full max-w-2xl" role="img" aria-label="Records flow from source systems through PILOT and come out verified">
      {sources.map(([name, y], i) => {
        const path = `M 160 ${y} C 220 ${y}, 210 180, 264 180`
        return (
          <g key={name}>
            <path d={path} className="flow-track" />
            <path d={path} className="flow-pulse" pathLength="100" strokeDashoffset={i * 33} />
            <rect x="0" y={y - 26} width="160" height="52" rx="12" fill="#172139" stroke="#2b395f" />
            <text x="80" y={y + 5} textAnchor="middle" fill="#f4f6fc" fontSize="15" fontWeight="600">{name}</text>
          </g>
        )
      })}
      <path d="M 364 180 L 440 180" className="flow-track" />
      <path d="M 364 180 L 440 180" className="flow-pulse flow-pulse-ok" pathLength="100" />
      <rect x="258" y="130" width="112" height="100" rx="24" fill="none" stroke="#465fff" strokeOpacity="0.35" strokeWidth="2" />
      <rect x="264" y="136" width="100" height="88" rx="18" fill="#465fff" />
      <text x="314" y="187" textAnchor="middle" fill="#ffffff" fontSize="20" fontWeight="700" letterSpacing="1">PILOT</text>
      <circle cx="492" cy="180" r="52" fill="#0d2b25" stroke="#32d583" strokeWidth="2" />
      <path d="M 471 180 l 14 14 l 28 -30" fill="none" stroke="#32d583" strokeWidth="6" strokeLinecap="round" strokeLinejoin="round" />
      <text x="492" y="258" textAnchor="middle" fill="#32d583" fontSize="15" fontWeight="600">Verified</text>
    </svg>
  )
}
