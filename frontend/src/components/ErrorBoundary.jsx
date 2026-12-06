import { Component } from 'react'

// Keeps one failing panel from blanking the whole app (the access gate and tabs stay usable).
export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }
  static getDerivedStateFromError(error) {
    return { error }
  }
  render() {
    if (this.state.error) {
      return (
        <section className="card" role="alert">
          <h2>Something went wrong in this panel</h2>
          <p className="muted">{String(this.state.error.message || this.state.error)}</p>
          <button className="ghost" onClick={() => this.setState({ error: null })}>Try again</button>
        </section>
      )
    }
    return this.props.children
  }
}
