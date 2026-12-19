import { getSystem, HALTS } from './api'
import Overview from './pages/Overview'
import { usePolling } from './usePolling'

export default function App() {
  const system = usePolling(getSystem, 5_000)
  const halt = system.data?.halted ? (system.data.halt_reason ?? 'UNKNOWN') : null

  return (
    <div className="shell">
      <header className="top">
        <h1>Alpaca Investor</h1>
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
      <Overview />
    </div>
  )
}
