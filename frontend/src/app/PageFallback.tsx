/** Shared low-layout-shift fallback for lazily loaded feature routes. */
export function PageFallback() {
  return (
    <div className="mp-route-skeleton" role="status" aria-live="polite" aria-label="Loading page">
      <span className="sr-only">Loading page…</span>
      <div className="mp-skeleton-line mp-skeleton-eyebrow" />
      <div className="mp-skeleton-line mp-skeleton-title" />
      <div className="mp-skeleton-line mp-skeleton-subtitle" />
      <div className="mp-skeleton-grid">
        <div className="mp-skeleton-panel" />
        <div className="mp-skeleton-panel" />
        <div className="mp-skeleton-panel" />
      </div>
      <div className="mp-skeleton-panel mp-skeleton-large" />
    </div>
  );
}
