import React from 'react';

interface Props {
  children: React.ReactNode;
}

interface State {
  error: Error | null;
}

/**
 * Shows a page with a way out when a part of the screen crashes; without it React leaves an empty window.
 * Give it a `key` that changes with the page, so that opening another page starts clean.
 */
export class ErrorBoundary extends React.Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    console.error('Page crashed', error, info.componentStack);
  }

  render(): React.ReactNode {
    if (!this.state.error) return this.props.children;
    return (
      <div role="alert" className="max-w-lg mx-auto mt-16 p-6 bg-slate-900 border border-red-800 rounded-xl text-center">
        <h2 className="text-base font-semibold text-white">This page stopped working</h2>
        <p className="mt-2 text-xs text-slate-400">
          Recording and alerts are not affected. Try again, or open another page from the menu.
        </p>
        <p className="mt-3 text-[11px] font-mono text-red-300 break-words">{this.state.error.message}</p>
        <button
          type="button"
          onClick={() => this.setState({ error: null })}
          className="mt-4 px-4 py-2 bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-semibold rounded-lg"
        >
          Try again
        </button>
      </div>
    );
  }
}
