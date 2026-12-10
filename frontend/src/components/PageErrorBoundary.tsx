import { Component, type ErrorInfo, type ReactNode } from "react";

/** A page that fails to load or render (often a lazy chunk lost after a redeploy) shows this instead of a blank
 * screen. App keys it by path, so opening another page clears the error. */
export class PageErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("Page failed to load", error, info.componentStack);
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="page" role="alert">
        <section className="his-box">
          <h2 className="his-box-title">This page could not be loaded</h2>
          <p className="his-box-empty">Reload the page and try again. Nothing you saved has been lost.</p>
          <button type="button" className="btn btn-primary" onClick={() => window.location.reload()}>
            Reload page
          </button>
        </section>
      </div>
    );
  }
}
