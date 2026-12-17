/**
 * Single-flight queue for conversation restores with latest-intent-wins.
 *
 * A running restore keeps its server round trip and cleanup semantics, but
 * only the latest queued target is kept. Callers receive a token that must be
 * checked after every await and immediately before committing UI state.
 */

export type RestoreOutcome = 'applied' | 'superseded' | 'rejected';

type RestoreJob = {
  sequence: number;
  resolve: (outcome: RestoreOutcome) => void;
  reject: (reason?: unknown) => void;
  run: (isCurrent: () => boolean) => RestoreOutcome | Promise<RestoreOutcome>;
};

export class LatestSessionRestoreQueue {
  private sequence = 0;
  private running = false;
  private pending: RestoreJob | null = null;

  enqueue(run: RestoreJob['run']): Promise<RestoreOutcome> {
    this.pending?.resolve('superseded');
    const sequence = ++this.sequence;
    return new Promise<RestoreOutcome>((resolve, reject) => {
      this.pending = { sequence, resolve, reject, run };
      void this.pump();
    });
  }

  /** Drop the queued target and prevent an in-flight attempt from committing. */
  invalidate(): void {
    this.sequence += 1;
    const pending = this.pending;
    this.pending = null;
    pending?.resolve('superseded');
  }

  private isCurrent(sequence: number): boolean {
    return sequence === this.sequence;
  }

  private async pump(): Promise<void> {
    if (this.running) return;
    this.running = true;
    try {
      while (this.pending) {
        const job = this.pending;
        this.pending = null;
        try {
          const outcome = await job.run(() => this.isCurrent(job.sequence));
          job.resolve(this.isCurrent(job.sequence) ? outcome : 'superseded');
        } catch (error) {
          if (this.isCurrent(job.sequence)) job.reject(error);
          else job.resolve('superseded');
        }
      }
    } finally {
      this.running = false;
    }
  }
}
