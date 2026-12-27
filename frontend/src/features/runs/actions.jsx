import { useNavigate } from 'react-router'
import { del, download, openReport } from '../../api/client'
import { hostOf } from '../../lib/format'
import { Menu, useConfirm, useToast } from '../../ui'
import { useActiveRuns } from '../../layout/ActiveRuns'
import { EXPORTS, exportPath } from './exports'
import { forgetRuns, runPath } from './useRun'

/** What can be done with a finished run, the same everywhere in the application. */
export function useRunActions() {
  const toast = useToast()
  const confirm = useConfirm()
  const { reload } = useActiveRuns()

  async function attempt(task) {
    try {
      return await task()
    } catch (error) {
      toast.error(error.message)
      return undefined
    }
  }

  return {
    open: runId => attempt(() => openReport(runId)),
    save: (runId, entry) => attempt(() => download(exportPath(runId, entry.format), `${runId}.${entry.file}`)),
    /** Resolves to ``true`` when the run was deleted. */
    async remove(run) {
      const agreed = await confirm({
        title: 'Delete this run?',
        body: `“${run.application_name || hostOf(run.url)}” (${run.run_id}) is deleted from this server, with its findings, screenshots and reports. This cannot be undone.`,
        action: 'Delete run',
        danger: true,
      })
      if (!agreed) return false
      const done = await attempt(async () => {
        await del(runPath(run.run_id))
        return true
      })
      if (!done) return false
      forgetRuns()
      reload()
      toast.success('The run was deleted.')
      return true
    },
  }
}

/** The settings of a run as a starting point for the next one. Sign-in data is never carried over. */
export function useTestAgain() {
  const navigate = useNavigate()
  return request => navigate('/new', { state: { request } })
}

export function ExportMenu({ runId, label = 'Download', size = 'md' }) {
  const actions = useRunActions()
  return <Menu label={label} icon="download" size={size} items={EXPORTS.map(entry => ({ label: entry.label, icon: entry.icon, onSelect: () => actions.save(runId, entry) }))} />
}
