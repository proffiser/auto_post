import { FileAudio2, FileImage, FileVideo2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { StudioAsset } from '@/lib/studioApi'

export function AssetVisual({ asset, className }: { asset?: StudioAsset; className?: string }) {
  const type = asset?.type
  if (asset && (type === 'image' || type === 'banner' || type === 'logo')) {
    return <img src={asset.fileUrl} alt="" loading="lazy" className={cn('h-full w-full object-cover', className)} />
  }
  if (asset && type === 'video') {
    if (asset.thumbnailUrl) return <img src={asset.thumbnailUrl} alt="" loading="lazy" className={cn('h-full w-full object-cover', className)} />
    return <video src={`${asset.fileUrl}#t=0.1`} muted playsInline preload="metadata" className={cn('h-full w-full object-cover', className)} />
  }
  const Icon = !asset || type === 'video' ? FileVideo2 : type === 'audio' || type === 'music' || type === 'voiceover' ? FileAudio2 : FileImage
  return (
    <div className={cn('flex h-full w-full items-center justify-center bg-gradient-to-br from-accent/20 via-surface-2 to-surface', className)}>
      <Icon className="size-10 text-accent-dim/70" strokeWidth={1.4} />
    </div>
  )
}
