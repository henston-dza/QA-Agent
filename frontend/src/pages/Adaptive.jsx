import OrchestrationView from '../features/recovery/OrchestrationView'
import RecoveryView from '../features/recovery/RecoveryView'
import { RunScopedPage, useChosenRun } from '../features/runs/RunPicker'
import { siteTestOf } from '../features/runs/useRun'

const EMPTY = { icon: 'adaptive', title: 'No autonomous run yet', text: 'Autonomous tests analyse failed steps and recover where that is safe. Start one to see how it adapted.' }

export default function Adaptive() {
  const choice = useChosenRun({ mode: 'autonomous' })
  return (
    <RunScopedPage title="Adaptive Execution" description="Why steps failed, whether repeating them was safe, and what the recovery achieved." choice={choice} empty={EMPTY}>
      {run => {
        const data = siteTestOf(run)
        return data ? <RecoveryView key={run.run_id} data={data} runId={run.run_id} /> : <OrchestrationView key={run.run_id} run={run} />
      }}
    </RunScopedPage>
  )
}
