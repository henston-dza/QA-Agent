import { PageHeader } from '../layout/PageContext'
import { Button, EmptyState } from '../ui'

export default function NotFound() {
  return (
    <>
      <PageHeader title="Page not found" />
      <EmptyState title="There is nothing at this address" action={<Button to="/" variant="primary">Go to the overview</Button>}>The link may be old, or the address has a typing error.</EmptyState>
    </>
  )
}
