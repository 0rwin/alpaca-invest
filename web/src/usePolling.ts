import { useCallback, useEffect, useRef, useState } from 'react'

export type Polled<T> = { data?: T; error?: string; at?: Date; loading: boolean; refresh: () => void }

/** Loads now, then repeats while the tab is visible. `load` must be a stable function. */
export function usePolling<T>(load: () => Promise<T>, everyMs: number): Polled<T> {
  const [state, setState] = useState<{ data?: T; error?: string; at?: Date }>({})
  const [loading, setLoading] = useState(true)
  const running = useRef(false)

  const refresh = useCallback(async () => {
    if (running.current) return
    running.current = true
    setLoading(true)
    try {
      setState({ data: await load(), at: new Date() })
    } catch (err) {
      // The old data is dropped, so stale numbers are never shown as current.
      setState({ error: err instanceof Error ? err.message : 'Something went wrong.' })
    } finally {
      running.current = false
      setLoading(false)
    }
  }, [load])

  useEffect(() => {
    const tick = () => {
      if (!document.hidden) void refresh()
    }
    const first = setTimeout(() => void refresh(), 0)
    const timer = setInterval(tick, everyMs)
    document.addEventListener('visibilitychange', tick)
    return () => {
      clearTimeout(first)
      clearInterval(timer)
      document.removeEventListener('visibilitychange', tick)
    }
  }, [refresh, everyMs])

  return { ...state, loading, refresh: () => void refresh() }
}
