import { useEffect, useRef } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router'
import DefectList from '../features/defects/DefectList'
import FindingsList from '../features/defects/FindingsList'
import Gallery from '../features/evidence/Gallery'
import CoverageView from '../features/exploratory/CoverageView'
import TestCases from '../features/exploratory/TestCases'
import LiveRun from '../features/live/LiveRun'
import { useProgress } from '../features/live/useProgress'
import OrchestrationView from '../features/recovery/OrchestrationView'
import RecoveryView from '../features/recovery/RecoveryView'
import AccessibilityView from '../features/runs/AccessibilityView'
import { ExportMenu, useRunActions, useTestAgain } from '../features/runs/actions'
import Questions from '../features/runs/Questions'
import { CheckOverview, SiteOverview, UnfinishedNotice } from '../features/runs/RunOverview'
import { siteTestOf, useRun, useRunEntry } from '../features/runs/useRun'
import ScenarioList from '../features/scenarios/ScenarioList'
import SiteExplorer from '../features/site/SiteExplorer'
import Structure from '../features/site/Structure'
import { useActiveRuns } from '../layout/ActiveRuns'
import { PageHeader } from '../layout/PageContext'
import { formatDateTime, formatDuration, hostOf, nameOf } from '../lib/format'
import { RUN_STATUS } from '../lib/status'
import { Button, CopyButton, EmptyState, ErrorState, IconButton, LoadingBlock, ModeBadge, PageLink, Panel, RunStatus, TabPanel, Tabs, useToast } from '../ui'

const PARENTS = [['Test Runs', '/runs']]

function tabsOf(run, data) {
  const pages = run.pages || []
  const shots = pages.filter(page => page.screenshot || page.dark_screenshot).length
  if (data) {
    return [
      { id: 'overview', label: 'Overview' },
      { id: 'site', label: 'Pages & Capabilities', count: data.site.pages.length },
      { id: 'scenarios', label: 'Scenarios', count: data.scenarios.length },
      { id: 'defects', label: 'Defects', count: data.defects.length },
      { id: 'orchestration', label: 'Recovery', count: data.recovery.attempts.length },
      { id: 'visual', label: 'Screenshots', count: shots },
      { id: 'accessibility', label: 'Accessibility' },
      { id: 'chat', label: 'Questions' },
    ]
  }
  return [
    { id: 'overview', label: 'Overview' },
    { id: 'findings', label: 'Findings', count: (run.findings || []).length },
    { id: 'tests', label: 'Test cases', count: (run.test_cases || []).length },
    { id: 'coverage', label: 'Coverage' },
    { id: 'visual', label: 'Screenshots', count: shots },
    { id: 'flow', label: 'Structure', count: pages.length },
    { id: 'accessibility', label: 'Accessibility' },
    // Some early records do not name the mode. Only a run with a workflow has an execution.
    ...(run.workflow_mode === 'autonomous' || run.execution_id ? [{ id: 'orchestration', label: 'Recovery' }] : []),
    { id: 'chat', label: 'Questions' },
  ]
}

/** Older links use names of tabs that were merged. */
const ALIASES = { site: { flow: 'site', findings: 'defects', tests: 'scenarios', coverage: 'overview' }, checks: { site: 'flow', scenarios: 'tests', defects: 'findings' } }

function Result({ run }) {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const actions = useRunActions()
  const testAgain = useTestAgain()
  const entry = useRunEntry(run.run_id)
  const data = siteTestOf(run)
  const tabs = tabsOf(run, data)
  const asked = params.get('tab') || 'overview'
  const wanted = ALIASES[data ? 'site' : 'checks'][asked] || asked
  const tab = tabs.some(entry => entry.id === wanted) ? wanted : 'overview'
  const item = params.get('item') || ''
  const { request = {} } = run
  const open = id => setParams(id === 'overview' ? {} : { tab: id })
  const url = request.url || ''
  const name = request.application_name || hostOf(url)

  return (
    <>
      <PageHeader
        title={name}
        parents={PARENTS}
        meta={
          <>
            <RunStatus status={run.status} />
            <ModeBadge mode={run.workflow_mode || 'exploratory'} />
            {url && <PageLink url={url} className="truncate">{hostOf(url)}</PageLink>}
            <span>{request.environment}</span>
            {entry && <span>{formatDateTime(entry.started_at || entry.created_at)}</span>}
            {run.metrics?.run_duration_s > 0 && <span className="num">{formatDuration(run.metrics.run_duration_s)}</span>}
            <span className="row"><code>{run.run_id}</code><CopyButton text={run.run_id} label="Copy run ID" /></span>
          </>
        }
        actions={
          <>
            <IconButton label="Delete run" icon="trash" variant="secondary" onClick={async () => { if (await actions.remove({ ...run, url })) navigate('/runs') }} />
            <Button icon="refresh" onClick={() => testAgain(request)}>Test again</Button>
            <ExportMenu runId={run.run_id} />
            <Button variant="primary" icon="external" onClick={() => actions.open(run.run_id)}>Open report</Button>
          </>
        }
      />
      <UnfinishedNotice run={run} />
      <Tabs label="Parts of the result" tabs={tabs} value={tab} onChange={open} />
      <TabPanel id={tab}>
        {tab === 'overview' && (data ? <SiteOverview run={run} data={data} onOpen={open} /> : <CheckOverview run={run} onOpen={open} />)}
        {tab === 'site' && <SiteExplorer site={data.site} runId={run.run_id} initial={asked === 'flow' ? 'structure' : 'pages'} />}
        {tab === 'scenarios' && <Panel flush><ScenarioList data={data} runId={run.run_id} selected={item} /></Panel>}
        {tab === 'defects' && <Panel flush><DefectList data={data} runId={run.run_id} selected={item} /></Panel>}
        {tab === 'findings' && <Panel flush><FindingsList findings={run.findings || []} runId={run.run_id} selected={item} /></Panel>}
        {tab === 'tests' && <Panel flush><TestCases cases={run.test_cases || []} runId={run.run_id} selected={item} /></Panel>}
        {tab === 'coverage' && <CoverageView coverage={run.coverage} />}
        {tab === 'orchestration' && (data ? <RecoveryView data={data} runId={run.run_id} /> : <OrchestrationView run={run} />)}
        {tab === 'visual' && <Gallery pages={run.pages || []} runId={run.run_id} />}
        {tab === 'flow' && <Panel flush><Structure edges={run.flow_graph || []} pages={run.pages || []} /></Panel>}
        {tab === 'accessibility' && <AccessibilityView run={run} />}
        {tab === 'chat' && <Questions runId={run.run_id} />}
      </TabPanel>
    </>
  )
}

/** Whether a run was stopped while it was still waiting. Such a run leaves no result behind. */
const neverStarted = progress => progress?.status === 'cancelled' && Boolean(progress.stages?.every(entry => entry.stage === 'queued'))

/** A run without a stored result: it ended before it began, it failed at once, or it was deleted. */
function NoResult({ runId, progress }) {
  const waited = neverStarted(progress)
  const failed = progress?.status === 'error'
  const title = waited ? 'Stopped before it started' : failed ? 'The run ended without a result' : 'There is no run with this ID'
  return (
    <>
      <PageHeader title={waited || failed ? nameOf(progress) : 'Run not found'} parents={PARENTS} />
      <EmptyState icon={waited ? 'minus-circle' : failed ? 'alert' : 'runs'} title={title} action={<><Button to="/new" icon="add">New Test</Button><Button to="/runs" variant="primary">All test runs</Button></>}>
        {waited ? 'The test was still waiting for a free slot. Nothing was tested, so there is no result.' : failed ? progress.error || 'The server gave no reason.' : <><code>{runId}</code> does not exist, or it was deleted.</>}
      </EmptyState>
    </>
  )
}

/** One run: live while it is in progress, then its result. */
export default function RunDetail() {
  const { runId } = useParams()
  const toast = useToast()
  const { reload: reloadActive } = useActiveRuns()
  const progress = useProgress(runId)
  const active = Boolean(progress.data && !progress.data.finished)
  const waited = neverStarted(progress.data)
  const run = useRun(runId, { enabled: !waited && Boolean(progress.data?.finished || progress.error?.status === 404) })

  // Say that the run ended when the person watched it end.
  const watched = useRef('')
  useEffect(() => {
    if (active) watched.current = runId
    else if (progress.data?.finished && watched.current === runId) {
      watched.current = ''
      reloadActive()
      const { status } = progress.data
      const text = `Test ${(RUN_STATUS[status]?.label || status).toLowerCase()}.`
      if (status === 'completed') toast.success(text)
      else toast.info(text)
    }
  }, [active, progress.data, runId, toast, reloadActive])

  if (active) return <LiveRun runId={runId} progress={progress.data} error={progress.error} />
  if (run.data) return <Result run={run.data} />
  if (waited || run.error?.status === 404) return <NoResult runId={runId} progress={progress.data} />
  const error = run.error || (progress.error && progress.error.status !== 404 ? progress.error : null)
  return (
    <>
      <PageHeader title={error ? 'Test run' : 'Loading test run'} name="Test run" parents={PARENTS} />
      {error ? <ErrorState error={error} onRetry={run.error ? run.reload : progress.reload} /> : <LoadingBlock label="Loading the test run" height={320} />}
    </>
  )
}
