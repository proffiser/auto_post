import type { CreativeScene } from '@/lib/studioApi'
import { Select } from '@/components/ui/Field'

const ROLES=['HOOK','SETUP','ACTION','REACTION','TENSION','PAYOFF','ENDING','CTA','FILLER']
export function CreativeScenes({ scenes,busy,change }: {
  scenes: CreativeScene[]; busy: boolean; change: (id:number,role:string) => void
}) {
  return <details className="card space-y-3 p-4"><summary className="cursor-pointer font-semibold">Сцены исходника · {scenes.length}</summary>
    <p className="py-3 text-xs text-fg-muted">Проверьте, где реакция и развязка. После изменения ролей нажмите «Пересобрать иначе» у нужного варианта.</p>
    <div className="grid max-h-[600px] gap-3 overflow-y-auto sm:grid-cols-2 xl:grid-cols-4">{scenes.map((scene,index) => <div key={scene.scene_id ?? index} className="space-y-2 rounded border border-border p-3">
      {scene.preview && <img src={scene.preview} alt={`Сцена ${scene.scene_id}`} className="aspect-video w-full bg-black object-contain" />}
      <p className="text-xs">Сцена {scene.scene_id ?? index+1} · {scene.start.toFixed(2)}–{scene.end.toFixed(2)} сек</p>
      <Select label="Роль" value={scene.scene_type ?? 'ACTION'} disabled={busy || !scene.scene_id} options={ROLES.map((role) => ({value:role,label:role}))} onChange={(e) => { if(scene.scene_id) change(scene.scene_id,e.target.value) }} />
      <p className="text-xs text-fg-muted">{scene.classificationSource==='ai' ? 'Предложено AI' : scene.classificationSource==='manual' ? 'Подтверждено оператором' : 'Предварительная роль'} · оценка {scene.score ?? '—'}</p>
      {scene.transcript && <p className="text-xs">Речь: {scene.transcript}</p>}{scene.ocr && <p className="text-xs">Текст в кадре: {scene.ocr}</p>}
    </div>)}</div>
  </details>
}
