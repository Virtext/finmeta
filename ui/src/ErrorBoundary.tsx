import { Component, type ReactNode } from 'react';

interface Props { children: ReactNode; }
interface State { error: Error | null; }

// Keep a render error from unmounting the entire app tree.
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  render() {
    if (this.state.error) {
      return (
        <div className="fatal">
          <strong>UI error</strong>
          <pre style={{ whiteSpace: 'pre-wrap' }}>{String(this.state.error)}</pre>
          {/* Leave the crashed route: re-rendering it would throw again. */}
          <button className="btn" onClick={() => { window.location.hash = '#/overview'; this.setState({ error: null }); }}>Back to overview</button>
        </div>
      );
    }
    return this.props.children;
  }
}
