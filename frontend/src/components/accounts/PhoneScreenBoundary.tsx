import { Component, type ReactNode } from 'react'

export class PhoneScreenBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    if (!this.state.failed) return this.props.children
    return <main role="alert" className="flex min-h-dvh items-center justify-center bg-bg p-6 text-fg">
      <div className="max-w-md space-y-4 rounded-xl border border-border bg-surface p-6">
        <h1 className="text-lg font-semibold">Не удалось открыть экран телефона</h1>
        <p className="text-sm text-fg-dim">Страница не загрузилась. Обновите окно, чтобы повторить подключение.</p>
        <div className="flex flex-wrap gap-3">
          <button type="button" onClick={() => window.location.reload()}
            className="rounded-lg bg-accent px-4 py-2 text-sm text-white">Обновить окно</button>
          <a href="/accounts" className="rounded-lg border border-border px-4 py-2 text-sm">К аккаунтам</a>
        </div>
      </div>
    </main>
  }
}
