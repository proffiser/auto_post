import { Check, MoreHorizontal } from 'lucide-react'
import { AssetVisual } from '@/components/studio/AssetVisual'
import { Button } from '@/components/ui/Button'
import type { StudioAsset } from '@/lib/studioApi'
import { formatBytes, formatDateTime, formatDuration } from '@/lib/utils'

const LABEL: Record<StudioAsset['type'], string> = {
  video: 'Видео', image: 'Изображение', audio: 'Аудио', music: 'Музыка',
  logo: 'Логотип', banner: 'Баннер', voiceover: 'Озвучка',
}

export function StudioAssetCard({ asset, selected, onToggle, onEdit }: {
  asset: StudioAsset
  selected?: boolean
  onToggle?: () => void
  onEdit?: () => void
}) {
  return (
    <div className={`overflow-hidden rounded-xl border bg-surface transition-colors ${selected ? 'border-accent' : 'border-border hover:border-accent/40'}`}>
      <div className="relative h-36 bg-surface-2">
        <AssetVisual asset={asset} />
        {onToggle && <button type="button" onClick={onToggle} aria-label={`${selected ? 'Убрать' : 'Выбрать'} ${asset.filename}`}
          className={`absolute left-2 top-2 flex size-6 items-center justify-center rounded-md border ${selected ? 'border-accent bg-accent text-white' : 'border-white/80 bg-black/40 text-white'}`}>
          {selected && <Check className="size-4" strokeWidth={3} />}
        </button>}
        {asset.durationMs !== null && <span className="absolute bottom-2 right-2 rounded bg-black/80 px-1.5 py-0.5 text-[11px] text-white">{formatDuration(asset.durationMs / 1000)}</span>}
      </div>
      <div className="flex items-start gap-2 p-3">
        <div className="min-w-0 flex-1">
          <p className="truncate text-[13px] font-medium text-fg" title={asset.filename}>{asset.filename}</p>
          <p className="mt-0.5 text-[11px] text-fg-muted">{LABEL[asset.type]} · {formatBytes(asset.sizeBytes / 1024 / 1024)}{asset.width && asset.height ? ` · ${asset.width}×${asset.height}` : ''}</p>
          {asset.tags.length > 0 && <p className="mt-1 truncate text-[11px] text-accent-dim">{asset.tags.map((tag) => `#${tag}`).join(' ')}</p>}
          <p className="mt-1 text-[11px] text-fg-muted">{formatDateTime(asset.createdAt)} · в проектах: {asset.usedInProjects}</p>
        </div>
        {onEdit && <Button size="icon" variant="ghost" aria-label={`Настроить ${asset.filename}`} onClick={onEdit} icon={<MoreHorizontal className="size-4" />} />}
      </div>
      {onToggle && <button type="button" onClick={onToggle} className="w-full border-t border-border-soft px-3 py-2 text-left text-xs text-accent-dim hover:bg-accent/10">{selected ? 'Выбрано' : 'Выбрать для проекта'}</button>}
      {(asset.type === 'audio' || asset.type === 'music' || asset.type === 'voiceover') && <div className="px-3 pb-3"><audio controls preload="none" src={asset.fileUrl} className="h-8 w-full" /></div>}
    </div>
  )
}
