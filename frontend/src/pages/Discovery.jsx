import { RunScopedPage, useChosenRun } from '../features/runs/RunPicker'
import { siteTestOf } from '../features/runs/useRun'
import BasicSite from '../features/site/BasicSite'
import SiteExplorer from '../features/site/SiteExplorer'

const EMPTY = { icon: 'discovery', title: 'No website explored yet', text: 'A test explores the website first. Its pages, controls and capabilities appear here.' }

export default function Discovery() {
  const choice = useChosenRun()
  return (
    <RunScopedPage title="Website Discovery" description="What HINSHO found on a website: its pages, controls, capabilities and how they are connected." choice={choice} empty={EMPTY}>
      {run => {
        const data = siteTestOf(run)
        return data ? <SiteExplorer key={run.run_id} site={data.site} runId={run.run_id} initial={choice.params.get('view') || 'pages'} /> : <BasicSite key={run.run_id} run={run} />
      }}
    </RunScopedPage>
  )
}
