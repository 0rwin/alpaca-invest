import { direction, errorText, getPositions, money, quantity } from '../api'
import { usePolling } from '../usePolling'

export default function Positions() {
  const { data, error, at, loading, refresh } = usePolling(getPositions, 5_000)
  const positions = data?.positions.data
  const problem = error ?? (data?.positions.error ? errorText(data.positions.error) : undefined)

  return (
    <main>
      <div className="title-row">
        <h2>Positions</h2>
        <p className="quiet">{at ? `Updated ${at.toLocaleTimeString()}` : ''}</p>
        <button type="button" onClick={refresh} disabled={loading && !at}>
          Refresh
        </button>
      </div>

      {problem && <p className="problem" role="alert">{problem}</p>}
      {!problem && !positions && <p className="quiet">Loading…</p>}
      {positions && positions.rows.length === 0 && (
        <p className="empty">You have no positions. Shares you hold in your paper account will show here.</p>
      )}
      {positions && positions.rows.length > 0 && (
        <div className="scroll" role="region" aria-label="Positions table" tabIndex={0}>
          <table>
            <thead>
              <tr>
                <th scope="col">Symbol</th>
                <th scope="col">Quantity</th>
                <th scope="col">Average cost</th>
                <th scope="col">Price</th>
                <th scope="col">Market value</th>
                <th scope="col">Unrealized P&amp;L</th>
              </tr>
            </thead>
            <tbody>
              {positions.rows.map((p) => (
                <tr key={p.symbol}>
                  <th scope="row">
                    {p.symbol}
                    {p.side !== 'long' && (
                      <span className="down"> {p.side === 'short' ? 'Short' : 'Side not reported'}</span>
                    )}
                  </th>
                  <td>{quantity(p.qty)}</td>
                  <td>{money(p.avg_entry_price)}</td>
                  <td>{money(p.current_price)}</td>
                  <td>{money(p.market_value)}</td>
                  <td className={direction(p.unrealized_pl)}>
                    {money(p.unrealized_pl, true)}
                    {p.unrealized_percent && ` (${p.unrealized_percent}%)`}
                  </td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr>
                <th scope="row" colSpan={4}>Total</th>
                <td>{money(positions.total_market_value)}</td>
                <td className={direction(positions.total_unrealized_pl)}>
                  {money(positions.total_unrealized_pl, true)}
                </td>
              </tr>
            </tfoot>
          </table>
        </div>
      )}
    </main>
  )
}
