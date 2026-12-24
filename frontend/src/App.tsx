import { lazy, Suspense } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { AppShell } from '@/components/layout/AppShell'
import { LoginPage } from '@/pages/LoginPage'
import { RegisterPage } from '@/pages/RegisterPage'
import { DashboardPage } from '@/pages/DashboardPage'
import { AccountsPage } from '@/pages/AccountsPage'
import { InstagramOnboardingPage } from '@/pages/InstagramOnboardingPage'
import { TikTokOnboardingPage } from '@/pages/TikTokOnboardingPage'
import { MailWorkerPage } from '@/pages/MailWorkerPage'
import { ProjectsPage } from '@/pages/ProjectsPage'
import { NewProjectPage } from '@/pages/NewProjectPage'
import { ProjectEditorPage } from '@/pages/ProjectEditorPage'
import { BulkUploadPage } from '@/pages/BulkUploadPage'
import { BatchPlannerPage } from '@/pages/BatchPlannerPage'
import { SchedulePage } from '@/pages/SchedulePage'
import { StudioMediaPage } from '@/pages/StudioMediaPage'
import { StudioSmartCutPage } from '@/pages/StudioSmartCutPage'
import { StudioCreativePage } from '@/pages/StudioCreativePage'
import { StudioMiningPage } from '@/pages/StudioMiningPage'
import { StudioLegacyRoute } from '@/pages/StudioLegacyRoute'
import { StudioEditorPage } from '@/pages/StudioEditorPage'
import { StudioWorkspacePage } from '@/pages/StudioWorkspacePage'
import { PostsPage } from '@/pages/PostsPage'
import { AnalyticsPage } from '@/pages/AnalyticsPage'
import { NotificationsPage } from '@/pages/NotificationsPage'
import { SettingsPage } from '@/pages/SettingsPage'
import { AIUsagePage } from '@/pages/AIUsagePage'
import { SupportPage } from '@/pages/SupportPage'
import { NotFoundPage } from '@/pages/NotFoundPage'
import { PhoneScreenBoundary } from '@/components/accounts/PhoneScreenBoundary'
import { AUTOPILOT_V2 } from '@/lib/autopilotApi'
const AutopilotPage = lazy(() => import('@/pages/AutopilotPage').then(m => ({ default:m.AutopilotPage })))
const autopilotScreen = <Suspense fallback={<div className="p-8">Открываем автопилот…</div>}><AutopilotPage /></Suspense>

const VmosLivePage = lazy(() => import('@/pages/VmosLivePage').then((module) => ({ default: module.VmosLivePage })))

export default function App() {
  const isStage = import.meta.env.VITE_STAGE_BANNER === '1'

  return (
    <>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
        <Route path="/devices/vmos/:accountId/live" element={<PhoneScreenBoundary><Suspense fallback={<div className="min-h-dvh bg-bg p-6 text-fg">Открываем экран телефона…</div>}><VmosLivePage /></Suspense></PhoneScreenBoundary>} />

        <Route element={<AppShell />}>
          <Route index element={<Navigate to="/dashboard" replace />} />
          <Route path="/dashboard" element={<DashboardPage />} />
          <Route path="/accounts" element={<AccountsPage />} />
          <Route path="/accounts/instagram-onboarding" element={<InstagramOnboardingPage />} />
          <Route path="/accounts/tiktok-onboarding" element={<TikTokOnboardingPage />} />
          <Route path="/mail-worker" element={<MailWorkerPage />} />
          <Route path="/auto-creatives" element={AUTOPILOT_V2 ? autopilotScreen : <StudioLegacyRoute kind="flows" />} />
          <Route path="/auto-creatives/flows/:flowId" element={AUTOPILOT_V2 ? autopilotScreen : <StudioLegacyRoute kind="flows" />} />
          <Route path="/auto-creatives/:flowId" element={AUTOPILOT_V2 ? autopilotScreen : <StudioLegacyRoute kind="flows" />} />
          <Route path="/studio" element={<StudioWorkspacePage />} />
          <Route path="/studio/flows/:flowId" element={AUTOPILOT_V2 ? <StudioLegacyRoute kind="flows" /> : <StudioWorkspacePage />} />
          <Route path="/studio/media" element={<StudioMediaPage />} />
          <Route path="/studio/mining" element={<StudioMiningPage />} />
          <Route path="/unique" element={<StudioLegacyRoute kind="variants" />} />
          <Route path="/unique/:id" element={<StudioLegacyRoute kind="variants" />} />
          <Route path="/studio/templates" element={<Navigate to="/studio?tab=templates" replace />} />
          <Route path="/studio/projects/new" element={<StudioWorkspacePage />} />
          <Route path="/studio/projects/:id" element={<StudioWorkspacePage />} />
          <Route path="/studio/projects/:id/smart-cut" element={<StudioSmartCutPage />} />
          <Route path="/studio/projects/:id/creative" element={<StudioCreativePage />} />
          <Route path="/studio/projects/:id/editor" element={<StudioEditorPage />} />
          <Route path="/studio/projects/:id/outputs" element={<StudioWorkspacePage />} />
          <Route path="/projects" element={<ProjectsPage />} />
          <Route path="/projects/new" element={<NewProjectPage />} />
          <Route path="/projects/upload" element={<BulkUploadPage />} />
          <Route path="/projects/:id" element={<ProjectEditorPage />} />
          <Route path="/schedule" element={<SchedulePage />} />
          <Route path="/schedule/batch" element={<BatchPlannerPage />} />
          <Route path="/posts" element={<PostsPage />} />
          <Route path="/analytics" element={<AnalyticsPage />} />
          <Route path="/notifications" element={<NotificationsPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/settings/ai-usage" element={<AIUsagePage />} />
          <Route path="/support" element={<SupportPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
      {isStage && (
        <div
          role="status"
          className="pointer-events-none fixed bottom-4 right-4 z-[100] rounded-lg bg-amber-500 px-3 py-2 text-sm font-bold text-slate-950 shadow-lg"
        >
          Тестовый стенд
        </div>
      )}
    </>
  )
}
