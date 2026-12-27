import { Component } from 'react'
import { ErrorState } from '../ui'

/** Keeps the navigation usable when a page fails, and says so instead of showing nothing. */
export default class PageBoundary extends Component {
  state = { error: null }

  static getDerivedStateFromError(error) {
    return { error }
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children
    return <ErrorState title="This page could not be shown" error={error} onRetry={() => this.setState({ error: null })} />
  }
}
