import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/Button'
import { Textarea } from '@/components/ui/Field'
import { Modal } from '@/components/ui/Modal'
import { accountsApi } from '@/lib/api'
import { useToast } from '@/store/toast'
import type { Account } from '@/types'

/** Сколько кук перечислить в подтверждении, чтобы человек узнал свою сессию. */
const ПОКАЗЫВАЕМ_КУК = 4

/**
 * Вставка готовых куки аккаунту.
 *
 * Зачем. Аккаунты покупают вместе с живой сессией. Входить в такой аккаунт
 * заново — лишний риск: площадка видит новый вход, а у нас на руках уже есть
 * рабочая сессия. Ручной вход через VNC для этого случая — работа впустую.
 *
 * Почему поле одно и без выбора формата. Продавец отдаёт куки в том виде, каким
 * пользуется сам: выгрузкой расширения, файлом `cookies.txt`, строкой из вкладки
 * сети. Формат определяет бэкенд (`services/cookies`), и заставлять человека
 * угадывать, что он держит в буфере обмена, незачем.
 */
export function CookiesModal({
  account,
  open,
  onClose,
  onSaved,
}: {
  account: Account | null
  open: boolean
  onClose: () => void
  onSaved: () => void
}) {
  const toast = useToast()
  const [текст, setТекст] = useState('')
  const [ошибка, setОшибка] = useState<string | undefined>()
  const [грузим, setГрузим] = useState(false)

  // Чужие куки в поле после закрытия — прямой путь положить сессию не тому
  // аккаунту. Чистим при каждом открытии.
  useEffect(() => {
    if (open) {
      setТекст('')
      setОшибка(undefined)
    }
  }, [open])

  async function сохранить() {
    if (!account) return
    if (!текст.trim()) {
      setОшибка('Вставьте куки')
      return
    }
    setГрузим(true)
    setОшибка(undefined)
    try {
      const свежий = await accountsApi.importSession(account.id, текст)
      toast.success(
        'Сессия загружена',
        `${свежий.username} — проверьте её кнопкой «Проверить сессию».`,
      )
      onSaved()
      onClose()
    } catch (e) {
      // Ошибку показываем у поля, а не тостом: исправлять её здесь же.
      setОшибка(e instanceof Error ? e.message : 'Не удалось загрузить сессию')
    } finally {
      setГрузим(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Вставить куки"
      description={
        account
          ? `${account.username}: сессия заменит текущую, входить в аккаунт не понадобится.`
          : undefined
      }
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={грузим}>
            Отмена
          </Button>
          <Button onClick={сохранить} loading={грузим}>
            Загрузить сессию
          </Button>
        </>
      }
    >
      <Textarea
        label="Куки"
        rows={10}
        spellCheck={false}
        value={текст}
        error={ошибка}
        onChange={(e) => setТекст(e.target.value)}
        placeholder={'sessionid=72%3Aabc...; ds_user_id=1234567\n\nили JSON из расширения, или содержимое cookies.txt'}
        className="font-mono text-[12.5px]"
      />
      <p className="mt-3 text-[12.5px] leading-relaxed text-fg-muted">
        Подойдёт любой ходовой формат: выгрузка расширения (Cookie-Editor,
        EditThisCookie), файл <code>cookies.txt</code>, снимок сессии или строка
        <code> Cookie</code> из вкладки сети. Домены и сроки, если их нет в
        исходнике, подставим по площадке.
      </p>
      <p className="mt-2 text-[12.5px] leading-relaxed text-fg-muted">
        Жива ли сессия, вставка не проверяет — это покажет «Проверить сессию»
        после загрузки.
      </p>
      {текст.trim() && !ошибка && <Предпросмотр текст={текст} />}
    </Modal>
  )
}

/**
 * Имена кук, которые видно в тексте.
 *
 * Не разбор — он на бэкенде. Это страховка от чужого буфера обмена: человек
 * должен увидеть, что вставил именно сессию, до того как заменит рабочие куки
 * аккаунта. Знаем два вида записи имени: `name=` в строке заголовка и
 * `"name": "..."` в выгрузке расширения.
 */
function имена_кук(текст: string): string[] {
  const из_json = [...текст.matchAll(/"name"\s*:\s*"([^"]+)"/g)].map((m) => m[1])
  if (из_json.length) return [...new Set(из_json)]
  const из_строки = [...текст.matchAll(/(?:^|[;\s])([A-Za-z_][\w-]*)=/g)].map((m) => m[1])
  return [...new Set(из_строки)]
}

function Предпросмотр({ текст }: { текст: string }) {
  const имена = имена_кук(текст)
  if (!имена.length) return null
  const ещё = имена.length - ПОКАЗЫВАЕМ_КУК
  return (
    <p className="mt-3 text-[12.5px] text-fg-dim">
      Похоже на куки: {имена.slice(0, ПОКАЗЫВАЕМ_КУК).join(', ')}
      {ещё > 0 ? ` и ещё ${ещё}` : ''}
    </p>
  )
}
