import type { CreativePlan, StudioOutput } from '@/lib/studioApi'
import { Button } from '@/components/ui/Button'

export function CreativeComparison({ plans, outputFor, busy, regenerate }: {
  plans: CreativePlan[]; outputFor: (plan: CreativePlan) => StudioOutput | undefined;
  busy: boolean; regenerate: (plan: CreativePlan) => void
}) {
  return <div className="card space-y-4 p-4">
    <h2 className="font-semibold">Сравнить варианты</h2>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
      {plans.filter((p) => !p.rejected).map((plan) => {
        const output = outputFor(plan)
        return <div key={plan.index} className="space-y-2 rounded-lg border border-border p-3">
          <strong>V{plan.index + 1} · {plan.duration.toFixed(1)} сек</strong>
          {output?.fileUrl ? <video controls preload="none" src={output.fileUrl} poster={output.thumbnailUrl ?? undefined} className="aspect-[9/16] w-full rounded bg-black" />
            : plan.openingPreview ? <img src={plan.openingPreview} alt={`Начало V${plan.index + 1}`} className="aspect-[9/16] w-full rounded bg-black object-contain" /> : null}
          <p className="text-xs">{plan.hookType ?? plan.strategy} · {plan.pacing}</p>
          <p className="text-xs">{plan.hookText}</p>
          <p className="text-xs text-fg-muted">Начало исходника: {plan.segments[0]?.start.toFixed(2)} сек</p>
          <p className="break-words text-xs text-fg-muted">Сцены: {plan.segments.map((s) => s.sceneId ?? `${s.start.toFixed(1)}–${s.end.toFixed(1)}`).join(' → ')}</p>
          <p className={`text-xs ${plan.diversityStatus !== 'PASS' ? 'text-danger' : 'text-fg-muted'}`}>
            Макс. похожесть: {plan.maxSimilarity ?? 0}% · {plan.diversityStatus ?? 'Нет проверки'}
          </p>
          {plan.diversityErrors?.map((error) => <p key={error} className="text-xs text-danger">{error}</p>)}
          <Button disabled={busy || !plan.variationMode} onClick={() => regenerate(plan)}>Пересобрать иначе</Button>
        </div>
      })}
    </div>
    <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <thead><tr><th>Пара</th><th>Похожесть</th><th>Первые 3 сек</th><th>Timeline</th><th>Сцены</th><th>Длительность</th><th>Текст</th><th>Аудио</th></tr></thead>
        <tbody>{plans.flatMap((plan) => (plan.similarityScores ?? []).filter((pair) => pair.variantIndex > plan.index).map((pair) =>
          <tr key={`${plan.index}-${pair.variantIndex}`}><td className="py-1">V{plan.index+1} / V{pair.variantIndex+1}</td>
            <td>{pair.creative_similarity}%</td><td>{pair.opening_similarity}%</td><td>{pair.timeline_similarity}%</td>
            <td>{pair.scene_similarity}%</td><td>{pair.duration_similarity}%</td><td>{pair.text_similarity}%</td><td>{pair.audio_similarity}%</td></tr>))}</tbody>
      </table>
    </div>
  </div>
}
