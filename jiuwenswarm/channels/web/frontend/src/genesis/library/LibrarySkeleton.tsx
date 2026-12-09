export interface LibrarySkeletonProps {
  variant: 'grouped' | 'list' | 'grid';
  caption?: string;
}

const GROUP_BLUEPRINTS = [
  { titleWidth: '34%', tagWidth: '64px', rows: ['56%', '42%', '48%'] },
  { titleWidth: '28%', tagWidth: '52px', rows: ['62%', '38%'] },
];

const LIST_WIDTHS = ['44%', '58%', '36%', '52%', '46%', '32%'];

export function LibrarySkeleton({ variant, caption }: LibrarySkeletonProps) {
  return (
    <div className="gl-skeleton-wrap" role="status" aria-live="polite" aria-busy="true">
      {caption ? (
        <div className="gl-skeleton-caption">
          <span className="gl-skeleton-pulse-dot" aria-hidden="true" />
          <span>{caption}</span>
        </div>
      ) : null}

      {variant === 'grouped' ? (
        <div className="gl-artifact-groups gl-skeleton-groups">
          {GROUP_BLUEPRINTS.map((group, groupIdx) => (
            <div key={groupIdx} className="gl-artifact-group gl-skeleton-group">
              <div className="gl-artifact-group-header gl-skeleton-group-header">
                <span className="gl-skel gl-skel--circle-xs" />
                <span className="gl-skel gl-skel--title" style={{ width: group.titleWidth }} />
                <span className="gl-skel gl-skel--pill" style={{ width: group.tagWidth }} />
                <span className="gl-skel gl-skel--time" />
              </div>
              <div className="gl-artifact-group-body">
                {group.rows.map((width, rowIdx) => (
                  <div key={rowIdx} className="gl-skeleton-row">
                    <span className="gl-skel gl-skel--check" />
                    <span className="gl-skel gl-skel--icon" />
                    <div className="gl-skeleton-row-main">
                      <span className="gl-skel gl-skel--line" style={{ width }} />
                      <span className="gl-skel gl-skel--subline" style={{ width: '24%' }} />
                    </div>
                    <span className="gl-skel gl-skel--meta" />
                    <span className="gl-skel gl-skel--time" />
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      ) : variant === 'grid' ? (
        <div className="gl-grid gl-skeleton-grid">
          {Array.from({ length: 8 }).map((_, idx) => (
            <div key={idx} className="gl-skeleton-card">
              <div className="gl-skeleton-card-top">
                <span className="gl-skel gl-skel--icon-lg" />
              </div>
              <span className="gl-skel gl-skel--line" style={{ width: idx % 2 === 0 ? '72%' : '58%' }} />
              <span className="gl-skel gl-skel--subline" style={{ width: '42%' }} />
            </div>
          ))}
        </div>
      ) : (
        <div className="gl-list-table gl-skeleton-list">
          {LIST_WIDTHS.map((width, idx) => (
            <div key={idx} className="gl-skeleton-row">
              <span className="gl-skel gl-skel--check" />
              <span className="gl-skel gl-skel--icon" />
              <div className="gl-skeleton-row-main">
                <span className="gl-skel gl-skel--line" style={{ width }} />
                <span className="gl-skel gl-skel--subline" style={{ width: idx % 2 === 0 ? '26%' : '18%' }} />
              </div>
              <span className="gl-skel gl-skel--meta" />
              <span className="gl-skel gl-skel--time" />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
