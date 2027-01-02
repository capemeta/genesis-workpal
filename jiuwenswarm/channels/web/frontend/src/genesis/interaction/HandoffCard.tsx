import { InteractionCard } from './InteractionCard';

export type HandoffCardProps = Readonly<{
  title: string;
  instruction: string;
  targetLabel: string;
  status?: string;
  verifyLabel: string;
  endLabel: string;
  reveal?: Readonly<{ label: string; onClick: () => void }>;
  onEnd: () => void;
} & (
  | { phase: 'waiting'; onVerify: () => void }
  | { phase: 'unavailable' | 'checking' | 'ending'; onVerify?: never }
)>;

export function HandoffCard(props: HandoffCardProps) {
  const { title, instruction, targetLabel, status, verifyLabel, endLabel, reveal, phase, onEnd } = props;
  const ending = phase === 'ending';
  return (
    <InteractionCard title={title} status={status} actions={
      <>
        {reveal && (
          <button type="button" disabled={ending} onClick={reveal.onClick} data-testid="interaction-reveal">
            {reveal.label}
          </button>
        )}
        <button type="button" className="wp-interaction-primary" disabled={phase !== 'waiting'}
          onClick={props.onVerify} data-testid="interaction-verify">
          {verifyLabel}
        </button>
        <button type="button" disabled={ending} onClick={onEnd} data-testid="interaction-end">
          {endLabel}
        </button>
      </>
    }>
      <strong>{targetLabel}</strong>
      <p>{instruction}</p>
    </InteractionCard>
  );
}
