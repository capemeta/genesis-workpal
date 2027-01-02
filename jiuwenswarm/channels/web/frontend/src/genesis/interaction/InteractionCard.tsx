import { useId, type ReactNode } from 'react';
import './interaction.css';

export type InteractionCardProps = Readonly<{
  title: string;
  children: ReactNode;
  status?: string;
  actions?: ReactNode;
}>;

export function InteractionCard({ title, children, status, actions }: InteractionCardProps) {
  const titleId = useId();
  return (
    <section className="wp-interaction" aria-labelledby={titleId} data-testid="interaction-card">
      <h3 id={titleId}>{title}</h3>
      {children}
      <div role="status" aria-live="polite" data-testid="interaction-status">{status}</div>
      {actions && <div className="wp-interaction-actions">{actions}</div>}
    </section>
  );
}
