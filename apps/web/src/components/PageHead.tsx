import type { ReactNode } from 'react';

export function PageHead({
  eyebrow,
  title,
  lede,
  side,
  crumbs,
}: {
  eyebrow: ReactNode;
  title: ReactNode;
  lede?: ReactNode;
  side?: ReactNode;
  crumbs?: ReactNode;
}) {
  return (
    <>
      {crumbs && <nav className="crumbs" aria-label="Breadcrumb">{crumbs}</nav>}
      <header className="page-head">
        <div>
          <p className="eyebrow">{eyebrow}</p>
          <h1 className="page-title">{title}</h1>
          {lede && <p className="page-lede">{lede}</p>}
        </div>
        {side && <div className="page-head-side">{side}</div>}
      </header>
    </>
  );
}
