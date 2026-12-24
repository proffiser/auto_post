import { useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link, useNavigate } from 'react-router-dom'
import { ArrowLeft, ExternalLink, Search, TrendingUp, X } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Input, Select } from '@/components/ui/Field'
import { PageTitle } from '@/components/ui/Misc'
import { miningApi, type MiningAlert, type MiningAnalysisJob, type MiningAuditEvent, type MiningCandidate, type MiningCandidateFilter, type MiningDNAInput, type MiningFunnel, type MiningMetric, type MiningPatternPerformance, type MiningPerformance, type MiningProfile, type MiningQueryPerformance } from '@/lib/miningApi'
import { studioApi, type StudioImportJob, type StudioProject } from '@/lib/studioApi'
import { useToast } from '@/store/toast'

type Tab = 'discover' | 'emerging' | 'trending' | 'saved' | 'references' | 'ready' | 'rejected'
const number = (value: number | null) => value == null ? '—' : new Intl.NumberFormat('ru-RU', { notation: 'compact', maximumFractionDigits: 1 }).format(value)
const date = (value: string | null) => value ? new Date(value).toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : 'Дата неизвестна'
const initialDNA: MiningDNAInput = {
  hook_type: '', structure: '', pacing: '', emotion: '', payoff_time: null, why_it_works: '', confirmed: false,
}

export function StudioMiningPage() {
  const toast = useToast()
  const navigate = useNavigate()
  const [tab, setTab] = useState<Tab>('discover')
  const [candidates, setCandidates] = useState<MiningCandidate[]>([])
  const [candidateQuery, setCandidateQuery] = useState('')
  const [candidatePlatform, setCandidatePlatform] = useState('')
  const [candidateLanguage, setCandidateLanguage] = useState('')
  const [candidateVertical, setCandidateVertical] = useState('')
  const [candidateTheme, setCandidateTheme] = useState('')
  const [candidateMinEngagement, setCandidateMinEngagement] = useState('')
  const [candidateMinViews, setCandidateMinViews] = useState('')
  const [candidateMinVelocity, setCandidateMinVelocity] = useState('')
  const [candidateMinTrend, setCandidateMinTrend] = useState('')
  const [candidateMaxAge, setCandidateMaxAge] = useState('')
  const [appliedFilters, setAppliedFilters] = useState<MiningCandidateFilter>({})
  const [hasMoreCandidates, setHasMoreCandidates] = useState(false)
  const [loadedCandidateCount, setLoadedCandidateCount] = useState(0)
  const [loadingCandidates, setLoadingCandidates] = useState(false)
  const [profiles, setProfiles] = useState<MiningProfile[]>([])
  const [kpis, setKpis] = useState<{ foundToday: number; trending: number; emerging: number; saved: number; createdFromReferences: number } | null>(null)
  const [funnel, setFunnel] = useState<MiningFunnel | null>(null)
  const [patterns, setPatterns] = useState<MiningPatternPerformance[]>([])
  const [alerts, setAlerts] = useState<MiningAlert[]>([])
  const [queryResults, setQueryResults] = useState<MiningQueryPerformance[]>([])
  const [projects, setProjects] = useState<StudioProject[]>([])
  const [projectId, setProjectId] = useState('')
  const [config, setConfig] = useState<{ enabled: boolean; youtubeConfigured: boolean; aiConfigured: boolean; aiAnalysesPerDay: number; aiAnalysesUsedToday: number; searchesPerDay: number; searchesUsedToday: number } | null>(null)
  const [selected, setSelected] = useState<MiningCandidate | null>(null)
  const [labelVertical, setLabelVertical] = useState('')
  const [labelTheme, setLabelTheme] = useState('')
  const [labelTags, setLabelTags] = useState('')
  const [analysis, setAnalysis] = useState<MiningAnalysisJob | null>(null)
  const [videoImport, setVideoImport] = useState<StudioImportJob | null>(null)
  const [metrics, setMetrics] = useState<MiningMetric[]>([])
  const [audit, setAudit] = useState<MiningAuditEvent[]>([])
  const [performance, setPerformance] = useState<MiningPerformance | null>(null)
  const [dna, setDNA] = useState(initialDNA)
  const [query, setQuery] = useState('')
  const [region, setRegion] = useState('')
  const [language, setLanguage] = useState('')
  const [duration, setDuration] = useState('short')
  const [channelId, setChannelId] = useState('')
  const [order, setOrder] = useState('date')
  const [age, setAge] = useState(48)
  const [publishedBefore, setPublishedBefore] = useState('')
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [profileName, setProfileName] = useState('')
  const [profileKeywords, setProfileKeywords] = useState('')
  const [minTrendScore, setMinTrendScore] = useState('')
  const [minVelocity, setMinVelocity] = useState('')
  const [profileMinViews, setProfileMinViews] = useState('')
  const [profileMinEngagement, setProfileMinEngagement] = useState('')
  const [profileVertical, setProfileVertical] = useState('')
  const [profileTheme, setProfileTheme] = useState('')

  useEffect(() => {
    if (!selected) return
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setSelected(null)
    }
    document.addEventListener('keydown', closeOnEscape)
    return () => {
      document.body.style.overflow = previousOverflow
      document.removeEventListener('keydown', closeOnEscape)
    }
  }, [selected?.id])

  useEffect(() => {
    void Promise.all([miningApi.config(), miningApi.kpis(), miningApi.funnel(), miningApi.profiles(), miningApi.patterns(), miningApi.alerts(), miningApi.queryPerformance(), studioApi.projects.list()])
      .then(([cfg, counts, result, saved, observed, detected, queries, projectPage]) => { setConfig(cfg); setKpis(counts); setFunnel(result); setProfiles(saved); setPatterns(observed); setAlerts(detected); setQueryResults(queries); setProjects(projectPage.items) })
      .catch((error) => toast.error('Не удалось открыть Creative Mining', error instanceof Error ? error.message : undefined))
  }, [])
  useEffect(() => {
    let active = true
    setLoadingCandidates(true)
    void miningApi.candidates({ feed: tab, ...appliedFilters, limit: 50 }).then((rows) => {
      if (!active) return
      setCandidates(rows)
      setHasMoreCandidates(rows.length === 50)
      setLoadedCandidateCount(rows.length)
    }).catch((error) => { if (active) toast.error('Не удалось загрузить референсы', error instanceof Error ? error.message : undefined) })
      .finally(() => { if (active) setLoadingCandidates(false) })
    return () => { active = false }
  }, [tab, appliedFilters])
  useEffect(() => {
    if (!profiles.some((profile) => profile.scanRequestedAt)) return
    const timer = window.setInterval(() => {
      void Promise.all([miningApi.profiles(), miningApi.candidates({ feed: tab, ...appliedFilters, limit: 50 }), miningApi.alerts()]).then(([saved, rows, detected]) => {
        setProfiles(saved)
        setCandidates((old) => [...rows, ...old.filter((item) => !rows.some((fresh) => fresh.id === item.id))])
        setAlerts(detected)
      }).catch(() => undefined)
    }, 15000)
    return () => window.clearInterval(timer)
  }, [profiles, tab, appliedFilters])
  useEffect(() => {
    if (!selected || !analysis || !['queued', 'processing'].includes(analysis.status)) return
    const candidateId = selected.id
    const timer = window.setInterval(() => {
      void miningApi.analysis(candidateId).then(async (job) => {
        if (!job) return
        setAnalysis(job)
        if (job.status === 'ready') {
          const [updated, events] = await Promise.all([miningApi.candidate(candidateId), miningApi.audit(candidateId)])
          setSelected((old) => old?.id === candidateId ? updated : old)
          setAudit(events)
          setDNA({ hook_type: updated.dna?.hook_type ?? '', structure: updated.dna?.structure ?? '',
            pacing: updated.dna?.pacing ?? '', emotion: updated.dna?.emotion ?? '',
            payoff_time: updated.dna?.payoff_time ?? null, why_it_works: updated.dna?.why_it_works ?? '', confirmed: false })
        }
      }).catch(() => undefined)
    }, 5000)
    return () => window.clearInterval(timer)
  }, [selected?.id, analysis?.status])

  useEffect(() => {
    if (!selected || !videoImport || !['queued', 'connecting', 'downloading', 'validating', 'processing'].includes(videoImport.status)) return
    let live = true
    const timer = window.setInterval(() => {
      void studioApi.imports.get(videoImport.id).then((job) => {
        if (!live) return
        setVideoImport(job)
        if (job.status === 'ready' && job.projectId) {
          setSelected(null)
          toast.success('Видео скачано и добавлено в уникализатор')
          navigate(`/unique/${job.projectId}`)
        }
      }).catch(() => undefined)
    }, 1500)
    return () => { live = false; window.clearInterval(timer) }
  }, [selected?.id, videoImport?.id, videoImport?.status])

  async function loadMoreCandidates() {
    setLoadingCandidates(true)
    try {
      const rows = await miningApi.candidates({ feed: tab, ...appliedFilters, offset: loadedCandidateCount, limit: 50 })
      setCandidates((old) => [...old, ...rows.filter((item) => !old.some((existing) => existing.id === item.id))])
      setHasMoreCandidates(rows.length === 50)
      setLoadedCandidateCount((old) => old + rows.length)
    } catch (error) { toast.error('Не удалось загрузить следующую страницу', error instanceof Error ? error.message : undefined) }
    finally { setLoadingCandidates(false) }
  }

  function applyCandidateFilters() {
    setAppliedFilters({ q: candidateQuery.trim() || undefined,
      provider: candidatePlatform ? candidatePlatform as 'youtube' | 'tiktok' : undefined,
      language: candidateLanguage.trim() || undefined,
      vertical: candidateVertical.trim() || undefined,
      theme: candidateTheme.trim() || undefined,
      min_views: candidateMinViews === '' ? undefined : Number(candidateMinViews),
      min_velocity: candidateMinVelocity === '' ? undefined : Number(candidateMinVelocity),
      min_engagement: candidateMinEngagement === '' ? undefined : Number(candidateMinEngagement) / 100,
      min_trend: candidateMinTrend === '' ? undefined : Number(candidateMinTrend),
      max_age_hours: candidateMaxAge === '' ? undefined : Number(candidateMaxAge) })
  }

  const visible = useMemo(() => candidates.filter((row) =>
    tab === 'saved' ? row.status === 'SAVED' : tab === 'rejected' ? row.status === 'REJECTED'
      : tab === 'emerging' ? row.isEmerging && row.status !== 'REJECTED'
      : tab === 'trending' ? (row.trendScore ?? 0) >= 70 && row.status !== 'REJECTED'
      : tab === 'references' || tab === 'ready' ? row.status !== 'REJECTED' && row.status !== 'ARCHIVED'
      : row.status !== 'REJECTED' && row.status !== 'ARCHIVED',
  ).sort((a, b) => tab === 'emerging' ? (b.velocityAcceleration ?? -1) - (a.velocityAcceleration ?? -1)
    : tab === 'trending' ? (b.trendScore ?? -1) - (a.trendScore ?? -1)
    : Date.parse(b.createdAt) - Date.parse(a.createdAt)), [candidates, tab])

  function merge(row: MiningCandidate) {
    setCandidates((old) => [row, ...old.filter((item) => item.id !== row.id)])
    setSelected((old) => old?.id === row.id ? { ...old, ...row } : old)
  }

  async function search() {
    if (!query.trim()) return
    setBusy(true)
    try {
      const found = await miningApi.search({
        query: query.trim(), region: region.trim() || undefined, language: language.trim() || undefined,
        duration: duration || undefined, channel_id: channelId.trim() || undefined,
        order, max_age_hours: age,
        published_before: publishedBefore ? new Date(publishedBefore).toISOString() : undefined,
      })
      setCandidates((old) => [...found, ...old.filter((item) => !found.some((row) => row.id === item.id))])
      void Promise.all([miningApi.config(), miningApi.kpis(), miningApi.queryPerformance()]).then(([cfg, counts, results]) => { setConfig(cfg); setKpis(counts); setQueryResults(results) }).catch(() => undefined)
      setTab('discover')
      toast.success(`Найдено ${found.length} видео`)
    } catch (error) { toast.error('Поиск не выполнен', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function addReference() {
    if (!url.trim()) return
    setBusy(true)
    try { merge(await miningApi.addReference(url.trim())); setUrl(''); toast.success('Ссылка сохранена как референс') }
    catch (error) { toast.error('Не удалось добавить ссылку', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function choose(row: MiningCandidate) {
    setSelected(row)
    setLabelVertical(row.metadata.vertical ?? '')
    setLabelTheme(row.metadata.theme ?? '')
    setLabelTags((row.metadata.tags ?? []).join(', '))
    setAnalysis(null)
    setVideoImport(null)
    setMetrics([])
    setAudit([])
    setPerformance(null)
    try {
      const [full, history, outcome, job, events, imported] = await Promise.all([miningApi.candidate(row.id), miningApi.metrics(row.id), miningApi.performance(row.id), miningApi.analysis(row.id), miningApi.audit(row.id), miningApi.sourceImport(row.id)])
      setSelected(full)
      setLabelVertical(full.metadata.vertical ?? '')
      setLabelTheme(full.metadata.theme ?? '')
      setLabelTags((full.metadata.tags ?? []).join(', '))
      setAnalysis(job)
      setVideoImport(imported)
      setMetrics(history)
      setAudit(events)
      setPerformance(outcome)
      setDNA(full.dna ? {
        hook_type: full.dna.hook_type ?? '', structure: full.dna.structure ?? '',
        pacing: full.dna.pacing ?? '', emotion: full.dna.emotion ?? '',
        payoff_time: full.dna.payoff_time, why_it_works: full.dna.why_it_works,
        confirmed: full.dna.confirmed,
      } : initialDNA)
    } catch (error) { toast.error('Не удалось открыть референс', error instanceof Error ? error.message : undefined) }
  }

  async function changeStatus(status: MiningCandidate['status']) {
    if (!selected) return
    setBusy(true)
    try { merge(await miningApi.setStatus(selected.id, status)); const [counts, result, events] = await Promise.all([miningApi.kpis(), miningApi.funnel(), miningApi.audit(selected.id)]); setKpis(counts); setFunnel(result); setAudit(events); toast.success('Референс обновлён') }
    catch (error) { toast.error('Не удалось обновить референс', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function saveLabels() {
    if (!selected) return
    setBusy(true)
    try {
      merge(await miningApi.setLabels(selected.id, { vertical: labelVertical, theme: labelTheme,
        tags: labelTags.split(',').map((tag) => tag.trim()).filter(Boolean) }))
      toast.success('Метки сохранены')
    } catch (error) { toast.error('Не удалось сохранить метки', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function downloadToStudio() {
    if (!selected) return
    if (videoImport?.status === 'ready' && videoImport.projectId) {
      setSelected(null)
      navigate(`/unique/${videoImport.projectId}`)
      return
    }
    setBusy(true)
    try {
      const job = videoImport?.status === 'failed'
        ? await studioApi.imports.retry(videoImport.id) : await miningApi.importVideo(selected.id)
      setVideoImport(job)
      if (job.status === 'ready' && job.projectId) {
        setSelected(null)
        navigate(`/unique/${job.projectId}`)
      }
    } catch (error) { toast.error('Не удалось скачать видео', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function saveDNA() {
    if (!selected) return
    setBusy(true)
    try {
      const result = await miningApi.saveDNA(selected.id, dna)
      setSelected({ ...selected, dna: result })
      setAudit(await miningApi.audit(selected.id))
      toast.success('Механика сохранена')
    } catch (error) { toast.error('Не удалось сохранить механику', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function analyzeSelected() {
    if (!selected) return
    setBusy(true)
    try {
      setAnalysis(await miningApi.analyze(selected.id))
      toast.success('Предварительный AI-анализ поставлен в очередь')
    } catch (error) { toast.error('Не удалось запустить AI-анализ', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function createProfile() {
    const keywords = profileKeywords.split(/\n|,/).map((item) => item.trim()).filter(Boolean)
    if (!profileName.trim() || !keywords.length) return
    setBusy(true)
    try {
      const row = await miningApi.createProfile({
        name: profileName.trim(), keywords, region: region.trim() || undefined,
        language: language.trim() || undefined, duration: duration || undefined,
        channel_id: channelId.trim() || undefined, order, max_age_hours: age, is_active: false,
        published_before: publishedBefore ? new Date(publishedBefore).toISOString() : undefined,
        min_trend_score: minTrendScore === '' ? null : Number(minTrendScore),
        min_velocity: minVelocity === '' ? null : Number(minVelocity),
        min_views: profileMinViews === '' ? null : Number(profileMinViews),
        min_engagement_rate: profileMinEngagement === '' ? null : Number(profileMinEngagement) / 100,
        vertical: profileVertical.trim() || null, theme: profileTheme.trim() || null,
      })
      setProfiles((old) => [row, ...old]); setProfileName(''); setProfileKeywords('')
      toast.success('Поисковый профиль сохранён')
    } catch (error) { toast.error('Не удалось создать профиль', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function toggleProfile(profile: MiningProfile) {
    setBusy(true)
    try {
      const updated = await miningApi.patchProfile(profile.id, { is_active: !profile.isActive })
      setProfiles((old) => old.map((row) => row.id === profile.id ? updated : row))
    } catch (error) { toast.error('Не удалось изменить профиль', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  async function scanProfile(profile: MiningProfile) {
    setBusy(true)
    try {
      const result = await miningApi.scanProfile(profile.id)
      setProfiles((old) => old.map((row) => row.id === profile.id ? result.profile : row))
      toast.success('Поиск поставлен в очередь. Результаты появятся здесь после обработки.')
    } catch (error) { toast.error('Не удалось выполнить поиск', error instanceof Error ? error.message : undefined) }
    finally { setBusy(false) }
  }

  return <div className="mx-auto max-w-[1500px] space-y-5">
    <Link to="/studio" className="inline-flex items-center gap-2 text-sm text-fg-dim hover:text-fg"><ArrowLeft className="size-4" /> Студия</Link>
    <PageTitle>Creative Mining</PageTitle>
    <p className="-mt-4 text-sm text-fg-dim">Находите растущие видео, измеряйте динамику и сохраняйте механики как референсы.</p>
    {kpis && <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">{([
      ['Найдено сегодня', kpis.foundToday], ['Растущие', kpis.trending], ['Ускоряются', kpis.emerging],
      ['Сохранено', kpis.saved], ['Создано по референсам', kpis.createdFromReferences],
    ] as const).map(([label, value]) => <div key={label} className="card p-4"><p className="text-xs text-fg-muted">{label}</p><strong className="mt-1 block text-xl text-fg">{number(value)}</strong></div>)}</div>}

    <div className="card space-y-4 p-5">
      <div className="grid gap-3 md:grid-cols-[1fr_110px_110px_140px_auto]">
        <Input value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter') void search() }} label="Поиск YouTube" placeholder="gaming reaction" />
        <Input value={region} onChange={(event) => setRegion(event.target.value.toUpperCase().slice(0, 2))} label="Регион" placeholder="US" />
        <Input value={language} onChange={(event) => setLanguage(event.target.value.toLowerCase().slice(0, 2))} label="Язык" placeholder="en" />
        <Input type="number" min={1} max={720} value={age} onChange={(event) => setAge(Number(event.target.value))} label="Не старше, ч" />
        <Button className="self-end" variant="primary" icon={<Search className="size-4" />} loading={busy} disabled={!config?.enabled || !config?.youtubeConfigured} onClick={() => void search()}>Найти</Button>
      </div>
      <div className="grid gap-3 md:grid-cols-[160px_170px_1fr_200px]">
        <Select label="Длительность" value={duration} onChange={(event) => setDuration(event.target.value)} options={[{ value: '', label: 'Любая' }, { value: 'short', label: 'До 4 минут' }, { value: 'medium', label: '4–20 минут' }, { value: 'long', label: 'Больше 20 минут' }]} />
        <Select label="Сортировка" value={order} onChange={(event) => setOrder(event.target.value)} options={[{ value: 'date', label: 'Сначала новые' }, { value: 'viewCount', label: 'По просмотрам' }, { value: 'relevance', label: 'По релевантности' }]} />
        <Input value={channelId} onChange={(event) => setChannelId(event.target.value)} label="ID канала (необязательно)" placeholder="UC..." />
        <Input type="datetime-local" value={publishedBefore} onChange={(event) => setPublishedBefore(event.target.value)} label="Опубликовано до" />
      </div>
      {!config?.youtubeConfigured && <p className="text-xs text-amber-300">Поиск ждёт ключ YouTube Data API. Ссылку на видео можно добавить вручную.</p>}
      {config?.youtubeConfigured && !config.enabled && <p className="text-xs text-amber-300">Поиск отключён настройкой CREATIVE_MINING_ENABLED. Ссылку можно добавить вручную.</p>}
      {config?.youtubeConfigured && <p className="text-xs text-fg-muted">Поисковых запросов сегодня: {config.searchesUsedToday} из {config.searchesPerDay}. Счётчик общий для тестового сайта.</p>}
      <div className="flex flex-wrap gap-2"><div className="min-w-64 flex-1"><Input value={url} onChange={(event) => setUrl(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter') void addReference() }} placeholder="YouTube или TikTok — прямая ссылка на видео" label="Добавить референс по ссылке" /></div><Button className="self-end" onClick={() => void addReference()} loading={busy}>Добавить</Button></div>
    </div>

    <div className="flex flex-wrap gap-2">
      {(['discover', 'emerging', 'trending', 'saved', 'references', 'ready', 'rejected'] as const).map((key) => <button key={key} onClick={() => setTab(key)} className={`rounded-lg border px-4 py-2 text-sm ${tab === key ? 'border-accent bg-accent/15 text-fg' : 'border-border text-fg-dim hover:text-fg'}`}>{{ discover: 'Найденные', emerging: 'Ускоряются', trending: 'Растущие', saved: 'Сохранённые', references: 'Референсы', ready: 'Готовы к созданию', rejected: 'Отклонённые' }[key]}</button>)}
    </div>
    <div className="card grid gap-2 p-3 md:grid-cols-[minmax(180px,1fr)_115px_115px_105px_105px_auto]">
      <Input value={candidateQuery} onChange={(event) => setCandidateQuery(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter') applyCandidateFilters() }} label="Название или канал" placeholder="gaming" />
      <Input type="number" min={0} value={candidateMinViews} onChange={(event) => setCandidateMinViews(event.target.value)} label="Просмотров от" />
      <Input type="number" min={0} value={candidateMinVelocity} onChange={(event) => setCandidateMinVelocity(event.target.value)} label="Скорость от" />
      <Input type="number" min={0} max={100} value={candidateMinTrend} onChange={(event) => setCandidateMinTrend(event.target.value)} label="Trend от" />
      <Input type="number" min={1} max={720} value={candidateMaxAge} onChange={(event) => setCandidateMaxAge(event.target.value)} label="Не старше, ч" />
      <Button className="self-end" onClick={applyCandidateFilters}>Применить</Button>
    </div>
    <div className="card grid gap-2 p-3 sm:grid-cols-2 lg:grid-cols-5">
      <Select label="Площадка" value={candidatePlatform} onChange={(event) => setCandidatePlatform(event.target.value)} options={[{ value: '', label: 'Все' }, { value: 'youtube', label: 'YouTube' }, { value: 'tiktok', label: 'TikTok' }]} />
      <Input label="Язык" value={candidateLanguage} onChange={(event) => setCandidateLanguage(event.target.value)} placeholder="en" />
      <Input label="Вертикаль" value={candidateVertical} onChange={(event) => setCandidateVertical(event.target.value)} placeholder="Gaming" />
      <Input label="Тема" value={candidateTheme} onChange={(event) => setCandidateTheme(event.target.value)} placeholder="Reaction" />
      <Input label="Вовлечение от, %" type="number" min={0} value={candidateMinEngagement} onChange={(event) => setCandidateMinEngagement(event.target.value)} />
    </div>
    <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
      {visible.map((row) => <button key={row.id} onClick={() => void choose(row)} className="card overflow-hidden text-left transition-colors hover:border-accent/60">
        <div className="aspect-video bg-surface-2">{row.thumbnailUrl && <img src={row.thumbnailUrl} alt="" loading="lazy" className="h-full w-full object-cover" />}</div>
        <div className="space-y-3 p-4">
          <div><h2 className="line-clamp-2 font-semibold text-fg">{row.title || `${row.provider === 'tiktok' ? 'TikTok' : 'YouTube'} · референс`}</h2><p className="mt-1 text-xs text-fg-muted">{row.channelName || row.provider} · {date(row.publishedAt)}</p></div>
          <div className="grid grid-cols-3 gap-2 text-xs text-fg-dim"><div><p>Просмотры</p><strong className="text-sm text-fg">{number(row.views)}</strong></div><div><p>Скорость</p><strong className="text-sm text-fg">{row.viewsVelocity == null ? 'Нет замера' : `${number(row.viewsVelocity)}/ч`}</strong></div><div><p>Trend</p><strong className="text-sm text-fg">{row.trendScore == null ? '—' : row.trendScore}</strong></div></div>
          {row.isEmerging && <span className="text-xs text-accent-dim">Скорость просмотров растёт</span>}
          <span className="inline-flex rounded-md border border-border px-2 py-1 text-[11px] text-fg-muted">{row.status === 'SAVED' ? 'Сохранено' : row.status === 'TRACKING' ? 'Отслеживается' : 'Найдено'}</span>
        </div>
      </button>)}
      {!visible.length && <div className="card col-span-full p-8 text-center text-sm text-fg-muted">{tab === 'trending' ? 'Для тренда нужны как минимум два замера просмотров.' : tab === 'emerging' ? 'Для ускорения нужны как минимум три замера просмотров свежего видео.' : 'Пока нет референсов в этой вкладке.'}</div>}
    </div>
    {hasMoreCandidates && <div className="flex justify-center"><Button loading={loadingCandidates} onClick={() => void loadMoreCandidates()}>Показать ещё</Button></div>}

    {funnel && <div className="card space-y-3 p-5"><h2 className="font-semibold">От референса к победителю</h2><div className="grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4"><span>Референсы → варианты: {funnel.referencesWithVariants}/{funnel.savedReferences}</span><span>Варианты → публикации: {funnel.variantsPublished}/{funnel.variantsCreated}</span><span>Публикации с оценкой 24 ч: {funnel.postsEvaluated24h}/{funnel.publishedPosts}</span><span>Победители: {funnel.winningPosts} публикаций · {funnel.winningReferences} референсов</span></div><p className="text-xs text-fg-muted">Критерий: просмотры за 24 ч выше P75 собственных публикаций аккаунта. Нужно минимум {funnel.minBaselinePosts} других замеров в том же окне. Без такого замера результат остаётся без оценки.</p></div>}
    <div className="card space-y-3 p-5">
      <h2 className="font-semibold">Результаты собственных креативов</h2>
      <p className="text-xs text-fg-muted">Группировка по подтверждённой механике референса. Просмотры берутся из последнего доступного замера публикаций, поэтому сравнивайте строки с похожим сроком жизни роликов.</p>
      {patterns.length ? <div className="overflow-x-auto"><table className="w-full min-w-[650px] text-left text-xs">
        <thead className="text-fg-muted"><tr><th className="py-2">Признак</th><th>Значение</th><th>Площадка</th><th>Посты</th><th>С метриками</th><th>Медиана</th><th>P75</th><th>P90</th></tr></thead>
        <tbody>{patterns.map((row) => <tr key={`${row.attribute}-${row.value}-${row.platform}`} className="border-t border-border text-fg-dim"><td className="py-2">{row.attribute}</td><td>{row.value}</td><td>{row.platform}</td><td>{row.posts}</td><td>{row.measuredPosts}</td><td>{number(row.medianViews)}</td><td>{number(row.p75Views)}</td><td>{number(row.p90Views)}</td></tr>)}</tbody>
      </table></div> : <p className="text-xs text-fg-muted">Пока нет опубликованных вариантов с подтверждённой Creative DNA и замерами.</p>}
    </div>

    <div className="card space-y-4 p-5">
      <div><h2 className="font-semibold">Поисковые профили</h2><p className="text-xs text-fg-muted">Сохраните запросы для повторного поиска. Автозапуск включается после настройки YouTube API.</p></div>
      <div className="grid gap-3 md:grid-cols-[220px_1fr_auto]"><Input value={profileName} onChange={(event) => setProfileName(event.target.value)} placeholder="Gaming US" /><Input value={profileKeywords} onChange={(event) => setProfileKeywords(event.target.value)} placeholder="gaming reaction, GTA moments" /><Button onClick={() => void createProfile()} disabled={!profileName.trim() || !profileKeywords.trim()}>Сохранить профиль</Button></div>
      <div className="grid gap-3 md:grid-cols-2"><Input type="number" min={0} max={100} value={minTrendScore} onChange={(event) => setMinTrendScore(event.target.value)} label="Уведомлять при тренде от 0 до 100" placeholder="Например, 80" /><Input type="number" min={0} value={minVelocity} onChange={(event) => setMinVelocity(event.target.value)} label="И скорости просмотров от, в час" placeholder="Например, 10000" /></div>
      <div className="grid gap-3 md:grid-cols-4"><Input type="number" min={0} value={profileMinViews} onChange={(event) => setProfileMinViews(event.target.value)} label="Просмотров от" /><Input type="number" min={0} max={100} value={profileMinEngagement} onChange={(event) => setProfileMinEngagement(event.target.value)} label="Вовлечение от, %" /><Input value={profileVertical} onChange={(event) => setProfileVertical(event.target.value)} label="Вертикаль" /><Input value={profileTheme} onChange={(event) => setProfileTheme(event.target.value)} label="Тема" /></div>
      <div className="flex flex-wrap gap-2">{profiles.map((profile) => <div key={profile.id} className="flex items-center gap-2 rounded-lg border border-border bg-surface-2 px-3 py-2 text-xs text-fg-dim"><span>{profile.name} · {profile.keywords.length} запросов · {profile.scanRequestedAt ? 'сканирование в очереди' : profile.lastError ? 'ошибка поиска' : profile.isActive ? 'активен' : 'выключен'}</span><button className="text-accent-dim hover:underline" disabled={busy || !!profile.scanRequestedAt || !config?.youtubeConfigured || !config.enabled} onClick={() => void scanProfile(profile)}>Запустить</button><button className="text-accent-dim hover:underline" disabled={busy || !config?.youtubeConfigured || !config.enabled} onClick={() => void toggleProfile(profile)}>{profile.isActive ? 'Выключить' : 'Включить'}</button></div>)}</div>
    </div>

    {queryResults.length > 0 && <div className="card space-y-3 p-5"><h2 className="font-semibold">Результаты поисковых запросов</h2><p className="text-xs text-fg-muted">Данные по последним 500 выполненным поискам. Один референс может встретиться в нескольких запросах.</p><div className="overflow-x-auto"><table className="w-full min-w-[600px] text-left text-xs"><thead className="text-fg-muted"><tr><th className="py-2">Запрос</th><th>Запуски</th><th>Найдено</th><th>Сохранено</th><th>Дали готовые ролики</th><th>Последний запуск</th></tr></thead><tbody>{queryResults.map((row) => <tr key={row.query} className="border-t border-border text-fg-dim"><td className="py-2">{row.query}</td><td>{row.runs}</td><td>{row.found}</td><td>{row.saved}</td><td>{row.renderedReferences}</td><td>{date(row.lastRunAt)}</td></tr>)}</tbody></table></div></div>}

    {alerts.length > 0 && <div className="card space-y-3 p-5"><h2 className="font-semibold">Сработавшие уведомления</h2><div className="space-y-2">{alerts.slice(0, 10).map((alert) => <button key={alert.id} className="flex w-full flex-wrap items-center justify-between gap-2 rounded-lg border border-border px-3 py-2 text-left text-xs hover:border-accent" onClick={() => { const row = candidates.find((item) => item.id === alert.candidateId); if (row) void choose(row) }}><span className="min-w-0 truncate">{alert.title || alert.url} · {alert.profile}</span><span className="text-fg-muted">{number(alert.viewsVelocity)}/ч · {number(alert.trendScore)}/100 · {date(alert.createdAt)}</span></button>)}</div></div>}

    {selected && createPortal(<div className="fixed inset-0 z-50 m-0 flex h-dvh justify-end overflow-hidden bg-black/60" onClick={() => setSelected(null)}><aside role="dialog" aria-modal="true" aria-label="Референс" className="flex h-full min-h-0 w-full max-w-xl flex-col overflow-hidden border-l border-border bg-surface shadow-2xl" onClick={(event) => event.stopPropagation()}>
      <div className="flex shrink-0 items-start justify-between gap-3 border-b border-border p-5"><h2 className="min-w-0 break-words text-lg font-semibold">{selected.title || `Референс ${selected.provider === 'tiktok' ? 'TikTok' : 'YouTube'}`}</h2><button className="shrink-0 p-1" aria-label="Закрыть" onClick={() => setSelected(null)}><X className="size-5" /></button></div>
      <div data-mining-drawer-scroll className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-6 pt-4" style={{ paddingBottom: 'max(2rem, env(safe-area-inset-bottom))' }}>
      <p className="mt-1 text-sm text-fg-muted">{selected.channelName} · {date(selected.publishedAt)}</p>
      {selected.provider === 'youtube' && /^[A-Za-z0-9_-]{11}$/.test(selected.providerReferenceId) && <iframe title={selected.title || 'YouTube'} src={`https://www.youtube.com/embed/${selected.providerReferenceId}`} allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" allowFullScreen className="mt-4 aspect-video w-full rounded-lg border border-border" />}
      <a href={selected.url} target="_blank" rel="noreferrer" className="mt-4 inline-flex items-center gap-1 text-sm text-accent-dim hover:underline">Открыть оригинал <ExternalLink className="size-4" /></a>
      <div className="mt-5 grid grid-cols-3 gap-2 rounded-lg border border-border p-3 text-sm"><div>Просмотры<strong className="block">{number(selected.views)}</strong></div><div>Лайки<strong className="block">{number(selected.likes)}</strong></div><div>Скорость<strong className="block">{selected.viewsVelocity == null ? 'Нужен второй замер' : `${number(selected.viewsVelocity)}/ч`}</strong></div></div>
      <div className="mt-2 grid grid-cols-3 gap-2 rounded-lg border border-border p-3 text-xs"><div>За 1 ч<strong className="block">{selected.viewsVelocity1h == null ? 'Нет замера' : `${number(selected.viewsVelocity1h)}/ч`}</strong></div><div>За 6 ч<strong className="block">{selected.viewsVelocity6h == null ? 'Нет замера' : `${number(selected.viewsVelocity6h)}/ч`}</strong></div><div>За 24 ч<strong className="block">{selected.viewsVelocity24h == null ? 'Нет замера' : `${number(selected.viewsVelocity24h)}/ч`}</strong></div></div>
      {selected.channelSubscribers != null && <p className="mt-2 text-xs text-fg-muted">Подписчиков канала: {number(selected.channelSubscribers)} · Относительный результат: {number(selected.relativePerformanceScore)}/100</p>}
      {performance && <div className="mt-3 rounded-lg border border-border p-3 text-sm"><h3 className="mb-2 font-semibold">Результат наших вариантов</h3><div className="grid grid-cols-2 gap-2 text-xs text-fg-dim"><span>Готовых роликов: {performance.readyOutputs}</span><span>Опубликовано: {performance.publishedPosts}</span><span>С метриками: {performance.measuredPosts}</span><span>Медиана просмотров: {number(performance.medianViews)}</span></div></div>}
      <div className="mt-3 flex flex-wrap gap-2"><Button size="sm" disabled={busy || selected.status === 'SAVED'} onClick={() => void changeStatus('SAVED')}>{selected.status === 'SAVED' ? 'Референс сохранён' : 'Сохранить референс'}</Button>{selected.provider === 'youtube' && <Button size="sm" onClick={() => void changeStatus('TRACKING')} icon={<TrendingUp className="size-4" />}>Отслеживать</Button>}<Button size="sm" onClick={() => void changeStatus('REJECTED')}>Отклонить</Button><Button size="sm" disabled={selected.provider !== 'youtube' || !config?.youtubeConfigured} onClick={() => void miningApi.refresh(selected.id).then(merge).catch((error) => toast.error('Не удалось обновить метрики', error instanceof Error ? error.message : undefined))}>Обновить метрики</Button></div>
      <div className="mt-4 space-y-2 rounded-lg border border-border p-3">
        <Button variant="primary" disabled={busy || selected.provider !== 'youtube' || (!!videoImport && ['queued', 'connecting', 'downloading', 'validating', 'processing'].includes(videoImport.status))} onClick={() => void downloadToStudio()}>{videoImport?.status === 'ready' ? 'Открыть в уникализаторе' : videoImport?.status === 'failed' ? 'Повторить скачивание' : 'Скачать в уникализатор'}</Button>
        <p className="text-xs text-fg-muted">Скачает выбранное видео, добавит его в исходники и откроет проект для обработки.</p>
        {videoImport && <p className="text-xs text-fg-dim">{{ queued: 'В очереди', connecting: 'Подключение к YouTube', downloading: 'Скачивание', uploading: 'Загрузка', validating: 'Проверка видео', processing: 'Подготовка', ready: 'Видео готово', failed: 'Ошибка скачивания', cancelled: 'Скачивание отменено' }[videoImport.status]}{videoImport.progress != null ? ` · ${videoImport.progress}%` : ''}{videoImport.errorMessage ? ` · ${videoImport.errorMessage}` : ''}</p>}
        {videoImport && ['queued', 'connecting', 'downloading'].includes(videoImport.status) && <Button size="sm" onClick={() => void studioApi.imports.cancel(videoImport.id).then(setVideoImport)}>Отменить скачивание</Button>}
        {videoImport?.status === 'ready' && videoImport.mediaAssetId && <a href={`/api/studio/assets/${videoImport.mediaAssetId}/file`} download className="inline-block text-sm text-accent-dim hover:underline">Скачать исходный файл на компьютер</a>}
      </div>
      <div className="mt-5 space-y-2 border-t border-border pt-4"><h3 className="font-semibold">Метки референса</h3><div className="grid grid-cols-2 gap-2"><Input label="Вертикаль" value={labelVertical} onChange={(event) => setLabelVertical(event.target.value)} placeholder="Gaming" /><Input label="Тема" value={labelTheme} onChange={(event) => setLabelTheme(event.target.value)} placeholder="Reaction" /></div><Input label="Теги через запятую" value={labelTags} onChange={(event) => setLabelTags(event.target.value)} placeholder="Fast, Result First, US" /><Button size="sm" disabled={busy} onClick={() => void saveLabels()}>Сохранить метки</Button></div>
      <div className="mt-6 space-y-2"><h3 className="font-semibold">История просмотров</h3>{metrics.length ? metrics.map((point) => <div key={point.timestamp} className="flex justify-between border-b border-border py-1 text-xs text-fg-dim"><span>{date(point.timestamp)}</span><strong>{number(point.views)}</strong></div>) : <p className="text-xs text-fg-muted">Снимков пока нет. Скорость появится после повторного замера.</p>}</div>
      <div className="mt-6 space-y-3 border-t border-border pt-5"><h3 className="font-semibold">Creative DNA · проверка оператором</h3><p className="text-xs text-fg-muted">AI-подсказка использует только обложку и метаданные. Темп, порядок сцен и время развязки проверьте по оригиналу перед подтверждением.</p>
        <Button size="sm" disabled={busy || !config?.enabled || !config.aiConfigured || !!selected.dna?.confirmed || analysis?.status === 'queued' || analysis?.status === 'processing'} onClick={() => void analyzeSelected()}>Предварительный AI-анализ</Button>
        {analysis && <p className="text-xs text-fg-muted">Статус анализа: {analysis.status}{analysis.error ? ` · ${analysis.error}` : ''}</p>}
        <div className="grid grid-cols-2 gap-2"><Input value={dna.hook_type} onChange={(event) => setDNA({ ...dna, hook_type: event.target.value })} label="Hook" placeholder="REACTION_FIRST" /><Input value={dna.structure} onChange={(event) => setDNA({ ...dna, structure: event.target.value })} label="Структура" placeholder="RESULT_FIRST" /><Input value={dna.pacing} onChange={(event) => setDNA({ ...dna, pacing: event.target.value })} label="Темп" placeholder="FAST" /><Input value={dna.emotion} onChange={(event) => setDNA({ ...dna, emotion: event.target.value })} label="Эмоция" placeholder="SURPRISE" /></div>
        <Input type="number" min={0} max={selected.durationSeconds ?? undefined} value={dna.payoff_time ?? ''} onChange={(event) => setDNA({ ...dna, payoff_time: event.target.value ? Number(event.target.value) : null })} label="Развязка, секунда" />
        <textarea value={dna.why_it_works} onChange={(event) => setDNA({ ...dna, why_it_works: event.target.value })} rows={3} placeholder="Почему эта механика может сработать" className="w-full rounded-lg border border-border bg-surface-2 p-3 text-sm text-fg" />
        <label className="flex items-center gap-2 text-xs text-fg-dim"><input type="checkbox" checked={dna.confirmed} onChange={(event) => setDNA({ ...dna, confirmed: event.target.checked })} /> Я просмотрел оригинал и подтверждаю описание механики</label>
        <Button variant="primary" disabled={!dna.hook_type || !dna.structure || !dna.confirmed} onClick={() => void saveDNA()}>Сохранить механику</Button>
      </div>
      {selected.dna?.confirmed && <div className="mt-6 space-y-3 border-t border-border pt-5"><h3 className="font-semibold">Создать варианты</h3><p className="text-xs text-fg-muted">Выберите проект со своим видеоисходником. Creative Factory сохранит связь вариантов с референсом.</p><Select label="Проект" value={projectId} onChange={(event) => setProjectId(event.target.value)} options={[{ value: '', label: 'Выберите проект' }, ...projects.map((project) => ({ value: project.id, label: project.name }))]} /><Button variant="primary" disabled={!projectId} onClick={() => navigate(`/studio/projects/${projectId}/creative?reference=${selected.id}`)}>Открыть Creative Factory</Button></div>}
      <div className="mt-6 space-y-2 border-t border-border pt-5"><h3 className="font-semibold">Журнал Creative Mining</h3>{audit.length ? audit.map((event) => <p key={event.id} className="text-xs text-fg-muted">{date(event.createdAt)} · {event.eventType}{event.postId ? ` · публикация #${event.postId}` : ''}</p>) : <p className="text-xs text-fg-muted">Событий пока нет.</p>}</div>
      </div>
    </aside></div>, document.body)}
  </div>
}
