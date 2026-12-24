import { http } from './api'
import { defaultFlow, type BannerPlacement, type FlowDraft, type FlowItem, type FlowOperation, type CreativeFlow, type FlowPerformance } from './autoCreativeApi'
import type { StudioMediaJob, StudioOutput, StudioProject, StudioImportJob } from './studioApi'

export interface StudioDesign {
  captionStyle: string; cta: string; banner: BannerPlacement | null
  localization: FlowDraft['localizationSettings']
}
export interface ChannelProfile {
  description:string;audience:string;exclusions:string;styleNotes:string
  positiveExamples:{itemId:string|null;comment:string}[];negativeExamples:{itemId:string|null;comment:string}[]
  sourceChannelIds:string[];bufferDays:number
}
export interface ChannelProfileState {
  initialOperationId?:string|null;initialCandidateId?:string|null
  inputHash:string;confirmed:boolean;active:boolean;trialOnly:boolean;autoAvailable?:boolean;sourceRightsConfirmed?:boolean
  interpretation?:{summary:string;suitable:string[];excluded:string[];visual_style:string;content_types:string[];negative_keywords:string[];clarification:string[]}
  sourceChannels?:{id:string;name:string}[];rightsMessage?:string|null;trialStatus?:string|null;trialError?:string|null
}
export const channelProfile=(description=''):ChannelProfile=>({description,audience:'',exclusions:'',styleNotes:'',positiveExamples:[],negativeExamples:[],sourceChannelIds:[],bufferDays:2})
export interface StudioWorkflow {
  channelProfile?:ChannelProfile|null
  name: string; sourceMode: string; sourceIds: string[]; candidateIds:string[]; clipOutputIds:number[]; sourceArrangement: string; rightsConfirmed: boolean
  searchBrief: FlowDraft['searchBrief']; variantSettings: FlowDraft['generationSettings'] & {variationMode:string;strategies:string[];similarityThreshold:number}
  searchIntervalHours:number;vertical:string;allowedGeos:string[];responsibleText:string;forbiddenClaims:string[];ageRestriction:number
  designSettings: StudioDesign; publishingSettings: FlowDraft['publishingSettings']
  platforms: string[]; accountGroupIds: string[]; geo: string[]; language: string; campaignId: string|null
  publishMode: string; approvalMode: string; autoRepeat: boolean; currentStep: string
}
export interface StudioWorkspace {
  autopilotFlowId?:string|null
  channelProfileState?:ChannelProfileState|null
  project: StudioProject; workflow: StudioWorkflow; projectType:string; flow:CreativeFlow|null
  items:FlowItem[]; outputs:StudioOutput[]; jobs:StudioMediaJob[]; legacy:boolean; assemblyError:string|null
}
export function defaultWorkflow():StudioWorkflow {
  const flow=defaultFlow()
  return {name:'Новый проект',sourceMode:'UPLOAD',sourceIds:[],candidateIds:[],clipOutputIds:[],sourceArrangement:'ALL',rightsConfirmed:false,
    searchBrief:flow.searchBrief,searchIntervalHours:6,vertical:'gaming',allowedGeos:[],responsibleText:'',forbiddenClaims:[],ageRestriction:18,variantSettings:{...flow.generationSettings,variationMode:'BALANCED',
      strategies:['REACTION_FIRST','RESULT_FIRST','QUESTION_HOOK','STORY','FAST_CUT'],similarityThreshold:75},
    designSettings:{captionStyle:'BOLD',cta:'',banner:null,localization:flow.localizationSettings},
    publishingSettings:flow.publishingSettings,platforms:['tiktok'],accountGroupIds:[],geo:['US'],language:'ru',campaignId:null,
    publishMode:'CREATE_ONLY',approvalMode:'ASSISTED',autoRepeat:false,currentStep:'SOURCE'}
}
const post=<T,>(path:string,payload:unknown={})=>http<T>('/studio'+path,{method:'POST',body:JSON.stringify(payload)})
export const studioWorkflowApi={
  flows:()=>http<{items:CreativeFlow[];kpis:Record<string,number>}>('/studio/flows'),
  create:(workflow:StudioWorkflow)=>post<StudioProject>('/projects',{name:workflow.name,workflow}),
  get:(id:string)=>http<StudioWorkspace>(`/studio/projects/${id}/workflow`),
  save:(id:string,workflow:StudioWorkflow)=>http<StudioWorkspace>(`/studio/projects/${id}/workflow`,{method:'PATCH',body:JSON.stringify(workflow)}),
  search:(id:string)=>post(`/projects/${id}/sources/search`),
  url:(id:string,url:string,rightsConfirmed:boolean)=>post<StudioImportJob>(`/projects/${id}/sources/url`,{url,rightsConfirmed}),
  select:(id:string,candidateId:string,rightsConfirmed=false,retry=false)=>post<FlowOperation>(`/projects/${id}/source-candidates/${candidateId}/select`,{rightsConfirmed,retry}),
  generate:(id:string)=>post(`/projects/${id}/variants/generate`),
  bulkStyle:(id:string,itemIds:string[],design:StudioDesign)=>post(`/projects/${id}/variants/bulk-style`,{itemIds,design}),
  submit:(id:string,payload:unknown)=>post<{accepted:number;rendering:number;scheduled:number;status:string}>(`/projects/${id}/schedule`,payload),
  captionDraft:(id:string,itemId:string,accountId:string,previewOutputId:number)=>post<{caption:string;previewOutputId:number}>(`/projects/${id}/variants/${itemId}/caption-draft`,{accountId,previewOutputId}),
  understandChannel:(id:string)=>post<ChannelProfileState>(`/projects/${id}/channel-profile/understand`),
  confirmChannel:(id:string,inputHash:string,sourceRightsConfirmed:boolean)=>post<ChannelProfileState>(`/projects/${id}/channel-profile/confirm`,{inputHash,sourceRightsConfirmed}),
  trialChannel:(id:string)=>post<{jobId:string;status:string;publicationAllowed:boolean}>(`/projects/${id}/channel-profile/trial?retry=true`),
  activateChannel:(id:string,mode:string,allowPublication=false,previewsConfirmed=false)=>post<ChannelProfileState>(`/projects/${id}/channel-profile/activate`,{mode,allowPublication,previewsConfirmed}),
  prepareDescription:(id:string,itemId:string)=>post(`/projects/${id}/variants/${itemId}/prepare-description`),
  mapFlow:(id:string)=>post<{projectId:string}>(`/flows/${id}/project`),
  repeat:(id:string)=>post<StudioWorkspace>(`/projects/${id}/convert-to-flow`),
  performance:(id:string)=>http<FlowPerformance>(`/studio/projects/${id}/performance`),
}
