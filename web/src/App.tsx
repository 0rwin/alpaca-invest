import { useEffect, useState } from 'react'
import { getSystem, HALTS } from './api'
import Bot from './pages/Bot'
import Orders from './pages/Orders'
import Overview from './pages/Overview'
import Positions from './pages/Positions'
import { usePolling } from './usePolling'

const PAGES = [
  { hash: '#overview', label: 'Overview', Page: Overview },
  { hash: '#bot', label: 'Bot', Page: Bot },
  { hash: '#positions', label: 'Positions', Page: Positions },
  { hash: '#orders', label: 'Orders', Page: Orders },
]
const current = () => PAGES.find((p) => p.hash === window.location.hash) ?? PAGES[0]

export default function App() {
  const [page, setPage] = useState(current)
  useEffect(() => {
    const onChange = () => setPage(current())
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  const system = usePolling(getSystem, 5_000)
  const halt = system.data?.halted ? (system.data.halt_reason ?? 'UNKNOWN') : null

  return (
    <div className="shell">
      <header className="top">
        <h1>Alpaca Investor</h1>
        <nav aria-label="Pages">
          {PAGES.map((p) => (
            <a key={p.hash} href={p.hash} aria-current={p === page ? 'page' : undefined}>
              {p.label}
            </a>
          ))}
        </nav>
        <p className="paper">PAPER</p>
      </header>
      {halt && (
        <p className="halt" role="alert">
          <strong>Trading is halted.</strong> {HALTS[halt] ?? `Reason: ${halt}.`}
        </p>
      )}
      {system.error && (
        <p className="halt" role="alert">
          <strong>Can't confirm whether trading is halted.</strong> {system.error}
        </p>
      )}
      <page.Page />
    </div>
  )
}
