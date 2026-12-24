import type { Post } from '@/types'

export function hasPostMetrics(post: Post): boolean {
  // Preserve measured legacy data that predates collection timestamps.
  return Boolean(post.statsCollectedAt) || Object.values(post.stats).some((value) => value > 0)
}

export function hasPostMetric(post:Post,key:'views'|'likes'|'comments'|'shares'):boolean {
  return post.statsAvailableMetrics ? post.statsAvailableMetrics.includes(key) : hasPostMetrics(post)
}

export function postMetricTitle(post:Post,key:string):string {
  const exact=post.statsMetricCollectedAt?.[key]
  const stamp=exact??(!Object.keys(post.statsMetricCollectedAt??{}).length?post.statsCollectedAt:null)
  return stamp?'Получено '+new Date(stamp).toLocaleString('ru-RU'):'Время получения этого показателя неизвестно'
}

export function postMetricsMessage(post:Post):string|null {
  if(post.metricsMessage && post.metricsStatus!=='UPDATED')return post.metricsMessage
  return null
}
