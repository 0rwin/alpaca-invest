import { CHECKS, getBot, money, when, type BotDecision } from '../api'
import { usePolling } from '../usePolling'

const SIGNALS: Record<string, string> = { BUY: 'Buy', SELL: 'Sell', HOLD: 'Do nothing', NO_DATA: 'No data' }
const explain = (code: string) => CHECKS[code] ?? code

const SENT: Record<string, string> = {
  ACCEPTED: 'Sent, waiting to fill',
  FILLED: 'Sent and filled',
  PARTIALLY_FILLED: 'Sent, partly filled',
  CANCELED: 'Sent, then cancelled',
  REJECTED: 'Rejected by Alpaca',
  UNKNOWN: 'Sent, result unknown',
  NOT_SUBMITTED: 'Not sent',
}

function result(d: BotDecision): string {
  if (d.sent) return SENT[d.sent.state] ?? d.sent.state
  if (d.would_send) return 'All checks passed'
  if (d.failed_checks.length) return 'Blocked'
  return 'No order needed'
}

export default function Bot() {
  const { data, error } = usePolling(getBot, 10_000)
  const report = data?.status?.last_report
  const problem = error ?? (data?.error ? "The bot's status record can't be read." : undefined)

  return (
    <main>
      <div className="title-row">
        <h2>Bot</h2>
        {data && <p className={data.running ? 'up' : 'quiet'}>{data.running ? 'Running' : 'Not running'}</p>}
      </div>
      <p className="practice">
        {data?.status?.mode === 'sending'
          ? 'The bot sends paper orders by itself. To stop it: python scripts/halt.py stop'
          : 'Practice mode: the bot records what it would do and sends no orders.'}
      </p>

      {problem && <p className="problem" role="alert">{problem}</p>}
      {!problem && !data && <p className="quiet">Loading…</p>}
      {data && !problem && !report && (
        <p className="empty">No decisions yet. Start the bot with: python scripts/run_bot.py</p>
      )}
      {report && (
        <>
          <p className="quiet">
            Last decisions: {when(report.at, true)}
            {report.scheduled ? '' : ', run by hand'}
          </p>
          {report.error && <p className="problem">No decisions were made. {explain(report.error)}</p>}
          {report.account_problems.map((p) => (
            <p key={p} className="problem">{explain(p)}</p>
          ))}
          {report.decisions.length > 0 && (
            <div className="scroll" role="region" aria-label="Bot decisions" tabIndex={0}>
              <table>
                <thead>
                  <tr>
                    <th scope="col">Symbol</th>
                    <th scope="col" className="text">Rule says</th>
                    <th scope="col">Last close</th>
                    <th scope="col">50-day</th>
                    <th scope="col">200-day</th>
                    <th scope="col" className="text">Order</th>
                    <th scope="col" className="text">Result</th>
                  </tr>
                </thead>
                <tbody>
                  {report.decisions.map((d) => (
                    <tr key={d.symbol}>
                      <th scope="row">{d.symbol}</th>
                      <td className="text">
                        {SIGNALS[d.signal] ?? d.signal}
                        <div className="quiet">{explain(d.reason)}</div>
                      </td>
                      <td>{money(d.close)}</td>
                      <td>{money(d.average_50)}</td>
                      <td>{money(d.average_200)}</td>
                      <td className="text">
                        {d.side ? `${d.side === 'buy' ? 'Buy' : 'Sell'} ${d.qty} at ${money(d.limit_price)}` : 'None'}
                      </td>
                      <td className="text">
                        <span className={d.would_send ? 'up' : d.failed_checks.length ? 'down' : ''}>{result(d)}</span>
                        {d.failed_checks.map((c) => (
                          <div key={c} className="quiet">{explain(c)}</div>
                        ))}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </main>
  )
}
