import { useCallback, useEffect, useRef, useState } from 'react'

export interface AsyncState<T> {
  data: T | undefined
  loading: boolean
  error: Error | undefined
  reload: () => void
  setData: (updater: T | ((prev: T | undefined) => T)) => void
}

/**
 * Загрузка данных с отменой устаревших ответов.
 * `deps` — то же, что у useEffect: смена фильтров перезапускает запрос.
 */
export function useAsync<T>(fn: () => Promise<T>, deps: unknown[]): AsyncState<T> {
  const [data, setData] = useState<T>()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<Error>()
  const [nonce, setNonce] = useState(0)
  const runId = useRef(0)

  // fn пересоздаётся каждый рендер — держим свежую ссылку без перезапуска эффекта.
  const fnRef = useRef(fn)
  fnRef.current = fn

  useEffect(() => {
    const id = ++runId.current
    setLoading(true)
    setError(undefined)
    fnRef
      .current()
      .then((res) => {
        if (id === runId.current) setData(res)
      })
      .catch((e: unknown) => {
        if (id === runId.current) setError(e instanceof Error ? e : new Error(String(e)))
      })
      .finally(() => {
        if (id === runId.current) setLoading(false)
      })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce])

  const reload = useCallback(() => setNonce((n) => n + 1), [])

  const patch = useCallback((updater: T | ((prev: T | undefined) => T)) => {
    setData((prev) => (typeof updater === 'function' ? (updater as (p: T | undefined) => T)(prev) : updater))
  }, [])

  return { data, loading, error, reload, setData: patch }
}

/** Отложенное значение — для поиска без запроса на каждый символ. */
export function useDebounced<T>(value: T, delay = 350): T {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), delay)
    return () => clearTimeout(t)
  }, [value, delay])
  return debounced
}

/** Refresh visible metrics without polling hidden tabs or resetting filters. */
export function useAutoRefresh(reload: () => void, intervalMs = 60_000) {
  const callback = useRef(reload)
  callback.current = reload
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === 'visible') callback.current()
    }
    const timer = window.setInterval(refresh, intervalMs)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [intervalMs])
}

export function useMediaQuery(query: string) {
  const [matches, setMatches] = useState(() =>
    typeof window === 'undefined' ? false : window.matchMedia(query).matches,
  )
  useEffect(() => {
    const mq = window.matchMedia(query)
    const onChange = () => setMatches(mq.matches)
    onChange()
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [query])
  return matches
}

/** Сохраняемое в localStorage состояние (сайдбар свёрнут/развёрнут и т.п.). */
export function usePersistentState<T>(key: string, initial: T) {
  const [value, setValue] = useState<T>(() => {
    try {
      const raw = localStorage.getItem(key)
      return raw ? (JSON.parse(raw) as T) : initial
    } catch {
      return initial
    }
  })
  useEffect(() => {
    try {
      localStorage.setItem(key, JSON.stringify(value))
    } catch {
      /* приватный режим — просто не сохраняем */
    }
  }, [key, value])
  return [value, setValue] as const
}

/** Размер контейнера — для SVG-графиков без искажения штрихов. */
export function useElementWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null)
  const [width, setWidth] = useState(0)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const ro = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width))
    ro.observe(el)
    setWidth(el.clientWidth)
    return () => ro.disconnect()
  }, [])
  return [ref, width] as const
}
