export type Account = {
  status: string | null
  cash: string | null
  equity: string | null
  buying_power: string | null
  multiplier: string | null
  day_pl: { amount: string | null; percent: string | null }
  warnings: string[]
}
export type Market = { is_open: boolean | null; next_open: string | null; next_close: string | null }
type Part<T> = { data: T; error: null } | { data: null; error: string }
export type Overview = { account: Part<Account>; market: Part<Market>; fetched_at: string }
export type System = { mode: string; halted: boolean; halt_reason: string | null }

const ERRORS: Record<string, string> = {
  ALPACA_TIMEOUT: 'Alpaca took too long to answer. Trying again shortly.',
  ALPACA_REJECTED_KEYS: 'Alpaca rejected your paper keys. Update them in .env, then restart the dashboard.',
  ALPACA_UNREACHABLE: "Can't reach Alpaca. Check your internet connection.",
  ALPACA_ERROR: 'Alpaca returned an error. Trying again shortly.',
  ALPACA_UNEXPECTED_REPLY: "Alpaca's reply wasn't in the expected format, so it isn't shown.",
}
export const errorText = (code: string) => ERRORS[code] ?? `Something went wrong (${code}).`

export const WARNINGS: Record<string, string> = {
  ACCOUNT_NOT_ACTIVE: "Alpaca doesn't report the account as active.",
  MARGIN_NOT_CONFIRMED_OFF: 'Margin is on or unknown. Your rules need a 1x multiplier.',
  SHORTING_NOT_CONFIRMED_OFF: 'Short selling is on or unknown. Your rules need it off.',
  BLOCKED_STATUS_NOT_CONFIRMED_CLEAR: "Alpaca didn't confirm that the account is free of trading blocks.",
}

export const HALTS: Record<string, string> = {
  HALT_STATE_UNREADABLE: "The saved halt record can't be read, so trading is treated as halted.",
}

async function get<T>(path: string): Promise<T> {
  let res: Response
  let body: unknown
  try {
    res = await fetch(`/api/broker/${path}`, { headers: { 'X-Dashboard': '1' } })
    body = await res.json()
  } catch {
    throw new Error("The Alpaca service isn't running. Restart the dashboard.")
  }
  if (!res.ok) throw new Error(errorText((body as { error?: string }).error ?? 'UNKNOWN'))
  return body as T
}
export const getOverview = () => get<Overview>('overview')
export const getSystem = () => get<System>('system')

const isDecimal = (v: string | null): v is string => v !== null && /^-?\d+(\.\d+)?$/.test(v)
const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })
const signedUsd = new Intl.NumberFormat('en-US', {
  style: 'currency', currency: 'USD', signDisplay: 'exceptZero',
})

/** Formats the broker's exact decimal text without going through a float. */
export function money(value: string | null, signed = false): string {
  if (!isDecimal(value)) return 'Not reported'
  return (signed ? signedUsd : usd).format(value as Intl.StringNumericLiteral)
}

export function direction(value: string | null): 'up' | 'down' | 'flat' {
  if (!isDecimal(value) || !/[1-9]/.test(value)) return 'flat'
  return value.startsWith('-') ? 'down' : 'up'
}

export function when(value: string | null): string {
  const date = new Date(value ?? '')
  return Number.isNaN(date.getTime())
    ? 'at an unknown time'
    : date.toLocaleString([], { weekday: 'long', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' })
}
