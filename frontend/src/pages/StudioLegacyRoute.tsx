import { Navigate, useParams } from 'react-router-dom'
import { AUTOPILOT_V2 } from '@/lib/autopilotApi'

export function StudioLegacyRoute({kind}:{kind:'flows'|'variants'}) {
  const {id,flowId}=useParams<{id:string;flowId:string}>()
  if(kind==='variants')return <Navigate replace to={id?`/studio/projects/${id}?view=variants`:'/studio?mode=variants'}/>
  if(AUTOPILOT_V2)return <Navigate replace to={flowId||id?`/auto-creatives/flows/${flowId??id}`:'/auto-creatives'}/>
  return <Navigate replace to={flowId||id?`/studio/flows/${flowId??id}`:'/studio?tab=automation'}/>
}
