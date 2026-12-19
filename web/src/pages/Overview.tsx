import { direction, errorText, getOverview, money, WARNINGS, when, type Market } from '../api'
import { usePolling } from '../usePolling'

function marketText(m: Market): [string, string] {
  if (m.is_open === null) return ['Not reported', "Alpaca didn't say whether the market is open."]
  return m.is_open ? ['Open', `Closes ${when(m.next_close)}`] : ['Closed', `Opens ${when(m.next_open)}`]
}

export default function Overview() {
  const { data, error, at, loading, refresh } = usePolling(getOverview, 15_000)
  const account = data?.account.data
  const market = data?.market.data
  const accountError = error ?? (data?.account.error ? errorText(data.account.error) : undefined)
  const marketError = data?.market.error ? errorText(data.market.error) : undefined
  const waiting = accountError ? 'Unavailable' : 'Loading…'
  const pl = account?.day_pl

  return (
    <main>
      <div className="title-row">
        <h2>Overview</h2>
        <p className="quiet">{at ? `Updated ${at.toLocaleTimeString()}` : ''}</p>
        <button type="button" onClick={refresh} disabled={loading}>
          Refresh
        </button>
      </div>

      {accountError && <p className="problem" role="alert">{accountError}</p>}

      <section className="equity" aria-label="Account value">
        <div>
          <h3>Equity</h3>
          <p className="big">{account ? money(account.equity) : waiting}</p>
        </div>
        <div>
          <h3>Day P&amp;L</h3>
          <p className={`big ${pl ? direction(pl.amount) : ''}`}>{pl ? money(pl.amount, true) : waiting}</p>
          {pl?.percent && <p className="quiet">{pl.percent}% since the last close</p>}
        </div>
      </section>

      <dl className="facts">
        <div>
          <dt>Cash</dt>
          <dd>{account ? money(account.cash) : waiting}</dd>
        </div>
        <div>
          <dt>Buying power</dt>
          <dd>{account ? money(account.buying_power) : waiting}</dd>
          {account?.multiplier && <dd className="quiet">{account.multiplier}x multiplier</dd>}
        </div>
        <div>
          <dt>Market</dt>
          <dd>{market ? marketText(market)[0] : marketError || error ? 'Unavailable' : 'Loading…'}</dd>
          {(market || marketError) && (
            <dd className="quiet">{market ? marketText(market)[1] : marketError}</dd>
          )}
        </div>
      </dl>

      {account && account.warnings.length > 0 && (
        <section className="warnings">
          <h3>This account doesn't match your trading rules</h3>
          <ul>
            {account.warnings.map((code) => (
              <li key={code}>{WARNINGS[code] ?? code}</li>
            ))}
          </ul>
        </section>
      )}
    </main>
  )
}
