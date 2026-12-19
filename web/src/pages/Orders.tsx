import { useState } from 'react'
import { errorText, getOpenOrders, getRecentOrders, money, quantity, when, type Order } from '../api'
import { usePolling } from '../usePolling'

const words = (value: string | null) => {
  const text = value?.replaceAll('_', ' ')
  return text ? text[0].toUpperCase() + text.slice(1) : 'Not reported'
}

function size(o: Order): string {
  if (o.qty !== null) return quantity(o.qty)
  return o.notional !== null ? money(o.notional) : 'Not reported'
}

function price(o: Order): string {
  if (o.limit_price !== null) return money(o.limit_price)
  return o.type === 'market' ? 'None (market)' : 'Not reported'
}

function List({ recent }: { recent: boolean }) {
  const { data, error, at, loading, refresh } = usePolling(recent ? getRecentOrders : getOpenOrders, 5_000)
  const orders = data?.orders.data
  const problem = error ?? (data?.orders.error ? errorText(data.orders.error) : undefined)

  return (
    <>
      <div className="list-row">
        <p className="quiet">{at ? `Updated ${at.toLocaleTimeString()}` : ''}</p>
        <button type="button" onClick={refresh} disabled={loading && !at}>
          Refresh
        </button>
      </div>
      {problem && <p className="problem" role="alert">{problem}</p>}
      {!problem && !orders && <p className="quiet">Loading…</p>}
      {orders && orders.rows.length === 0 && (
        <p className="empty">{recent ? 'This account has no orders yet.' : 'You have no open orders.'}</p>
      )}
      {orders && orders.rows.length > 0 && (
        <div className="scroll" role="region" aria-label="Orders table" tabIndex={0}>
          <table>
            <thead>
              <tr>
                <th scope="col">Symbol</th>
                <th scope="col" className="text">Status</th>
                <th scope="col" className="text">Order</th>
                <th scope="col">Quantity</th>
                <th scope="col">Filled</th>
                <th scope="col">Limit price</th>
                <th scope="col">Average fill</th>
                <th scope="col">Submitted</th>
                <th scope="col" className="text">Placed from</th>
              </tr>
            </thead>
            <tbody>
              {orders.rows.map((o, i) => (
                <tr key={`${o.submitted_at}-${o.symbol}-${i}`}>
                  <th scope="row">{o.symbol}</th>
                  <td className={`text${o.status === 'rejected' ? ' down' : ''}`}>{words(o.status)}</td>
                  <td className="text">
                    {words(o.side)}, {o.type?.replaceAll('_', ' ') ?? 'type not reported'}
                  </td>
                  <td>{size(o)}</td>
                  <td>{quantity(o.filled_qty)}</td>
                  <td>{price(o)}</td>
                  <td>{o.filled_avg_price === null ? 'None yet' : money(o.filled_avg_price)}</td>
                  <td>{o.submitted_at ? when(o.submitted_at, true) : 'Not reported'}</td>
                  <td className="text">
                    {o.placed_here === null ? 'Not reported' : o.placed_here ? 'This app' : 'Elsewhere'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {orders?.may_have_more && (
        <p className="quiet">Showing the newest {orders.rows.length}. Alpaca may have older ones.</p>
      )}
    </>
  )
}

export default function Orders() {
  const [recent, setRecent] = useState(false)
  return (
    <main>
      <div className="title-row">
        <h2>Orders</h2>
        <div className="switch" role="group" aria-label="Which orders">
          <button type="button" aria-pressed={!recent} onClick={() => setRecent(false)}>
            Open
          </button>
          <button type="button" aria-pressed={recent} onClick={() => setRecent(true)}>
            Recent
          </button>
        </div>
      </div>
      {/* The key starts each view empty, so one list is never shown under the other's name. */}
      <List key={String(recent)} recent={recent} />
    </main>
  )
}
